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
