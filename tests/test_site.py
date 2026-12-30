"""The safety checks both DM sites share (browser.Site), tried on each real backend with a stand-in for Chrome."""
import traceback
from unittest.mock import MagicMock

import pytest
from playwright import sync_api

from mini_terminal import browser
from mini_terminal.discord_dm import Discord
from mini_terminal.dm import Chat, NotSent, NotSignedIn, StoppedBeforeSend, Unconfirmed
from mini_terminal.instagram import DM_PATH, Instagram

SAM = Chat("101", "Sam Lee")
URL = "http://127.0.0.1:9"
PRIVATE = "Sam wrote: my secret"


@pytest.fixture(params=["discord", "instagram"])
def site(request, monkeypatch):
    """A backend with a chat open and "hi" about to be sent. Nothing here can start Chrome."""
    monkeypatch.setattr(sync_api, "sync_playwright", MagicMock(side_effect=AssertionError("Chrome was started")))
    if request.param == "discord":
        d = Discord(URL)
        d._open, d.box = SAM, MagicMock()
        monkeypatch.setattr(d, "_composer", lambda chat: d.box)
        monkeypatch.setattr(d, "_read", lambda chat: [])
        monkeypatch.setattr(d, "_check", lambda: None)
        monkeypatch.setattr(d, "_draft", lambda box: "hi" if d._page.keyboard.insert_text.called else "")
        d.box.evaluate.return_value = ("hi", "Message @Sam Lee")
        d.reader = "_composer"
    else:
        d = Instagram(URL + DM_PATH)
        d._open = (SAM, "101")

        def read():
            return {"url": f"{URL}{DM_PATH}t/101", "panes": ["Sam Lee"], "messages": [],
                    "last": -1, "chats": [], "composers": ["hi" if d.box.fill.called else ""]}
        monkeypatch.setattr(d, "_read", read)
        monkeypatch.setattr(d, "_look", read)
        d.reader = "_read"
    d._page, d._context, d._playwright = MagicMock(), MagicMock(), MagicMock()
    d._page.is_closed.return_value = False
    d._page.url = f"{URL}/channels/@me/101"
    d._page.locator().filter().count.return_value = 0
    if request.param == "instagram":
        d.box = d._page.locator().filter()
        d.box.count.return_value = 1
    d.box.element_handle.return_value = d.box  # so that every key pressed on it is counted together
    return d


def fails(monkeypatch, site, name, error):
    monkeypatch.setattr(site, name, MagicMock(side_effect=error))


def test_a_sign_in_check_before_enter_says_nothing_was_sent(site, monkeypatch):
    context, playwright = site._context, site._playwright
    fails(monkeypatch, site, site.reader, NotSignedIn("sign in"))
    with pytest.raises(StoppedBeforeSend, match="sign in"):
        site.send(SAM, "hi")
    assert not site.box.press.called and site._page is None
    context.close.assert_called_once_with()
    playwright.stop.assert_called_once_with()
    for again in (site.chats, lambda: site.open_chat(SAM)):
        with pytest.raises(NotSignedIn, match="sign in"):
            again()


def test_a_problem_before_enter_is_not_sent(site, monkeypatch):
    fails(monkeypatch, site, site.reader, RuntimeError("the page changed"))
    with pytest.raises(NotSent, match="the page changed"):
        site.send(SAM, "hi")
    assert not site.box.press.called


@pytest.mark.parametrize("error", [sync_api.Error(PRIVATE), RuntimeError("the page changed")])
def test_a_problem_at_enter_is_unconfirmed_and_never_quotes_the_page(site, error):
    site.box.press.side_effect = error
    with pytest.raises(Unconfirmed) as e:
        site.send(SAM, "hi")
    assert [call.args for call in site.box.press.call_args_list] == [("Enter",)]
    assert PRIVATE not in "".join(traceback.format_exception(e.value))


def test_a_window_closed_at_enter_is_said_and_let_go(site):
    context = site._context
    site.box.press.side_effect = sync_api.Error("gone")
    site._page.is_closed.return_value = True
    with pytest.raises(Unconfirmed, match="window was closed"):
        site.send(SAM, "hi")
    assert site._page is None and context.close.called


def test_only_listing_or_opening_starts_chrome(site, monkeypatch):
    started = MagicMock()
    monkeypatch.setattr(site, "_start", started)
    site._page = None
    site.leave()
    site._open = SAM if isinstance(site, Discord) else (SAM, "101")
    with pytest.raises(NotSent, match="window is closed"):
        site.send(SAM, "hi")
    with pytest.raises(RuntimeError, match="window is closed"):
        site.messages()
    assert not started.called


def test_leaving_that_fails_closes_chrome(site, monkeypatch):
    context, playwright = site._context, site._playwright
    fails(monkeypatch, site, "_in_chat", sync_api.Error(PRIVATE))
    context.close.side_effect = sync_api.Error("already gone")
    with pytest.raises(RuntimeError, match="didn't respond"):
        site.leave()
    assert site._page is None and context.close.called and playwright.stop.called


def test_an_open_window_or_missing_sign_in_starts_nothing(site, monkeypatch):
    site._page = None
    with pytest.raises(NotSignedIn, match="mt login"):
        site.chats()
    site._stopped = ""
    site.folder.mkdir(parents=True)
    monkeypatch.setattr(browser, "in_use", lambda folder: folder == site.folder)
    with pytest.raises(RuntimeError, match="still open"):
        site.chats()


def test_chrome_keeps_its_sandbox(site, monkeypatch):
    monkeypatch.setattr(sync_api, "sync_playwright", fake := MagicMock())
    fake().start().chromium.launch_persistent_context().pages[0].goto().status = 200
    launch = fake().start().chromium.launch_persistent_context
    launch.reset_mock()
    site._page = None
    site.folder.mkdir(parents=True)
    site._start()
    assert launch.call_args.kwargs["chromium_sandbox"] is True and launch.call_count == 1


def test_leaving_waits_for_the_chat_to_go_before_loading_the_page(site, monkeypatch):
    waits = site._page.wait_for_timeout
    site._page.url = f"{URL}/channels/@me/101"
    site._page.locator().filter().count.return_value = 1
    monkeypatch.setattr(site, "_in_chat", lambda: waits.call_count < 3)
    monkeypatch.setattr(site, "_load_home", load := MagicMock(return_value=True))
    site.leave()
    assert waits.call_count == 3 and not load.called and site._page
    monkeypatch.setattr(site, "_in_chat", lambda: True)  # now it never goes
    monkeypatch.setattr(browser, "LEAVE_WAIT", 0.01)
    with pytest.raises(RuntimeError, match="couldn't leave"):
        site.leave()
    assert load.call_count == 1 and site._page is None


@pytest.mark.parametrize("step", ["leave", "close"])
def test_a_chat_left_or_closed_must_be_opened_again_before_sending(site, monkeypatch, step):
    """Even if the page still, or again, shows that chat."""
    page = site._page
    monkeypatch.setattr(site, "_in_chat", lambda: False)
    getattr(site, step)()
    site._page = page
    with pytest.raises(NotSent, match="isn't the"):
        site.send(SAM, "hi")
    assert not site.box.press.called
