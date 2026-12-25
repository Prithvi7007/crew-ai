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
        page.screenshot(path=str(review/f"bai-redesign-{theme}-1440.png"))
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
