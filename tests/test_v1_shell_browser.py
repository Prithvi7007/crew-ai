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
