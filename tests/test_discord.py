"""Discord backend against a local fixture page, in real Chrome with a throwaway profile."""
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from mini_terminal import browser, discord_dm
from mini_terminal.discord_dm import Discord, PageChanged, _same
from mini_terminal.dm import Chat, NotSent, NotSignedIn, Unconfirmed

HTML = (Path(__file__).parent / "fixtures" / "discord.html").read_text()
SAM, TRIP, NEW = Chat("101", "Sam Lee"), Chat("102", "Trip, July"), Chat("103", "Newbie")
TIMEOUT = 10  # reached only on failure; tests that must time out set a shorter one just before
needs_chrome = pytest.mark.skipif(not browser.CHROME.exists(), reason="Google Chrome isn't installed")


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """Nothing here may reach the real site or the real profile, even by mistake."""
    monkeypatch.setenv("MINI_TERMINAL_HOME", str(tmp_path))
    monkeypatch.setitem(browser.SITES, "discord", "http://127.0.0.1:9/channels/@me")


@pytest.fixture(scope="module")
def site():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.server.seen.append(self.path)
            body = HTML.replace("__MODE__", self.server.mode).replace("__FRIENDS__", str(self.server.friends)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):  # the fixture reports what it saw
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.mode, server.friends, server.seen = "", 3, []
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    yield server
    server.shutdown()


@pytest.fixture(scope="module")
def shared(site, tmp_path_factory):
    d = Discord(f"http://127.0.0.1:{site.server_port}", tmp_path_factory.mktemp("chrome"),
                headless=True, real_keychain=False, timeout=TIMEOUT, confirm_timeout=TIMEOUT)
    yield d
    d.close()


@pytest.fixture
def discord(shared, site):
    site.mode, site.friends = "", 3  # few enough that the list needs no scrolling
    shared._stopped, shared._open, shared._direct, shared._doubtful, shared._known = "", None, set(), {}, set()
    shared.timeout = shared.confirm_timeout = TIMEOUT
    if shared._page:
        shared._page.goto("about:blank")
    site.seen.clear()
    return shared


def presses(d):
    return d._page.evaluate("window.presses")


def draft(d):
    return d._page.get_by_role("textbox").inner_text().strip()


@needs_chrome
def test_lists_every_dm_though_only_some_are_drawn(discord, site):
    site.friends = 37
    chats = discord.chats()
    assert discord.chats() == chats  # a refresh reads the same list again
    assert len(chats) == 40 and len({c.id for c in chats}) == 40
    assert chats[0] == Chat("101", "Sam Lee", unread=True, group=False)
    assert chats[1] == Chat("102", "Trip, July", group=True)


@needs_chrome
def test_reads_messages_in_order_with_grouped_authors(discord, site):
    discord.chats()
    got = discord.open_chat(SAM)
    assert [(m.sender, m.text, m.mine) for m in got] == [
        ("Sam Lee", "Hi", False), ("Sam Lee", "how are you 🙂", False),
        ("Jamie", "ok", True), ("Jamie", "[media]", True),
        ("Discord", "Sam Lee started a call.", False),
        ("Sam Lee", "line one\nline two[31m", False), ("Jamie", "same", True)]
    assert "Dec 25" in got[0].when
    assert discord.messages() == got
    assert len([p for p in site.seen if p.startswith("/channels")]) == 1  # no second page load


@needs_chrome
def test_grouped_author_comes_from_position_when_nothing_names_it(discord, site):
    site.mode = "no-ref"
    assert discord.open_chat(SAM)[1].sender == "Sam Lee"


@needs_chrome
def test_empty_chat_and_group(discord):
    assert discord.open_chat(NEW) == []
    assert [m.sender for m in discord.open_chat(TRIP)] == ["Kim", "Lou"]
    discord.send(TRIP, "hello all")
    assert discord.messages()[-1].text == "hello all"


@needs_chrome
def test_goes_to_newest_messages(discord, site):
    site.mode = "old-view"
    assert discord.open_chat(SAM)[-1].text == "newest"


@needs_chrome
@pytest.mark.parametrize("text, shown", [
    ("same", "same"), ("**bold** :)", "bold 🙂"), ("👍", "👍"), ("hi @Sam", "hi @Sam"),
    ("a < b & c", "a < b & c")])
def test_send_once_and_confirm(discord, text, shown):
    discord.open_chat(SAM)
    count = len(discord.messages())
    discord.send(SAM, text)
    got = discord.messages()
    assert presses(discord) == 1 and len(got) == count + 1
    assert got[-1].mine and got[-1].text == shown and draft(discord) == ""


@needs_chrome
def test_send_link_with_preview_is_confirmed(discord, site):
    site.mode = "preview"
    discord.open_chat(SAM)
    discord.send(SAM, "see http://localhost/x")
    assert presses(discord) == 1
    assert discord.messages()[-1].text == "see http://localhost/x [media]"


@needs_chrome
@pytest.mark.parametrize("mode", ["swallow", "never", "unmarked", "fail", "other", "theirs"])
def test_unconfirmed_send_raises_and_never_retries(discord, site, mode):
    site.mode = mode
    discord.open_chat(SAM)
    if mode != "fail":  # the others show their wrong outcome at once; "fail" ends by itself
        discord.confirm_timeout = 0.5
    with pytest.raises(Unconfirmed):
        discord.send(SAM, "same")  # the same text is already in the chat
    assert presses(discord) == 1 and draft(discord) == ""


@needs_chrome
@pytest.mark.parametrize("mode", ["draft", "wrong-composer", "no-composer", "sticky-list"])
def test_not_sent_when_the_box_is_not_right(discord, site, mode):
    site.mode = mode
    discord.open_chat(SAM)
    with pytest.raises(NotSent):
        discord.send(SAM, "hi @Sam")
    assert presses(discord) == 0
    if mode != "no-composer":
        assert draft(discord) == ("half written" if mode == "draft" else "")


@needs_chrome
def test_never_sends_to_another_chat(discord):
    with pytest.raises(NotSent, match="isn't the open chat"):
        discord.send(SAM, "hi")
    discord.open_chat(TRIP)
    with pytest.raises(NotSent, match="isn't the open chat"):
        discord.send(SAM, "hi")
    # The page moved to another chat by itself (or the user clicked one).
    discord._page.locator('a[href="/channels/@me/103"]').click()
    discord._page.get_by_role("textbox", name="Message @Newbie").wait_for()
    with pytest.raises(NotSent, match="no longer showing"):
        discord.send(TRIP, "hi")
    with pytest.raises(RuntimeError, match="no longer showing"):
        discord.messages()
    assert presses(discord) == 0


@needs_chrome
@pytest.mark.parametrize("mode", ["no-author", "foreign", "nameless", "id-only"])
def test_unreadable_messages_raise(discord, site, mode):
    site.mode = mode
    discord.chats()
    with pytest.raises(PageChanged):
        discord.open_chat(SAM)


def names(messages):
    return {m.sender for m in messages if m.mine}, {m.sender for m in messages if not m.mine}


@needs_chrome
@pytest.mark.parametrize("mode, chat, senders", [
    ("renamed", SAM, {"Sam Lee", "Jamie", "Discord"}),     # my name was read wrongly
    ("nickname", SAM, {"Sam Lee", "Jamie", "Samantha", "Discord"}),  # someone unexpected in the chat
    ("nickname-same", SAM, {"Jamie"}),                     # the friend's real name is the same as mine
    ("group-namesake", TRIP, {"Kim", "Lou", "Jamie"})])    # so is a group member's
def test_messages_are_only_marked_mine_when_that_is_certain(discord, site, mode, chat, senders):
    site.mode = mode
    discord.chats()
    assert names(discord.open_chat(chat)) == (set(), senders)


@needs_chrome
def test_refuses_to_send_when_my_name_was_read_wrongly(discord, site):
    site.mode = "renamed"
    discord.chats()
    discord.open_chat(SAM)
    with pytest.raises(NotSent, match="which name"):
        discord.send(SAM, "hello")
    assert presses(discord) == 0 and draft(discord) == ""


@needs_chrome
def test_same_name_as_friend_raises(discord, site):
    site.mode = "namesake"
    discord.chats()
    with pytest.raises(RuntimeError, match="same name"):
        discord.open_chat(SAM)


@needs_chrome
@pytest.mark.parametrize("mode", ["blank", "bad-label", "no-dms"])
def test_unrecognised_list_raises(discord, site, mode):
    site.mode = mode
    discord._start()
    discord.timeout = 0.5  # the fixture draws its list after 0.05 s
    with pytest.raises(PageChanged):
        discord.chats()


@needs_chrome
@pytest.mark.parametrize("mode", ["login", "captcha-page"])
def test_sign_in_page_stops_for_good(discord, site, mode):
    site.mode = mode
    with pytest.raises(NotSignedIn):
        discord.chats()
    assert discord._page is None
    site.seen.clear()
    with pytest.raises(NotSignedIn):
        discord.open_chat(SAM)
    assert not site.seen  # the site isn't loaded again


@needs_chrome
def test_captcha_after_sending_says_so(discord, site):
    site.mode = "captcha"
    discord.open_chat(SAM)
    with pytest.raises(NotSignedIn) as e:
        discord.send(SAM, "hello")
    assert not isinstance(e.value, NotSent)


@needs_chrome
def test_locked_profile(discord, monkeypatch):
    discord.chats()

    def second():  # its own thread, because Playwright allows one per thread
        d = Discord(discord.base, discord.folder, headless=True, real_keychain=False, timeout=2)
        with ThreadPoolExecutor(1) as pool, pytest.raises(RuntimeError, match="still open"):
            pool.submit(d.chats).result()

    second()
    # Chrome's own refusal is recognised too, if the lock wasn't seen first.
    monkeypatch.setattr(browser, "in_use", lambda folder: False)
    second()
    assert discord.chats()  # the first one is unharmed


@needs_chrome
def test_closed_window_then_reopen(discord):
    discord.chats()
    discord._page.close()
    with pytest.raises(RuntimeError, match="window was closed"):
        discord.chats()
    assert discord._page is None
    assert discord.chats()


def test_without_a_profile_nothing_starts():
    d = Discord()
    with pytest.raises(NotSignedIn, match="mt login discord"):
        d.chats()
    assert d._playwright is None
    d.close()


def test_launch_settings_for_the_real_profile(monkeypatch):
    """The real settings, checked with a fake so no test opens Chrome with the real Keychain."""
    from playwright import sync_api
    fake = MagicMock()
    monkeypatch.setattr(sync_api, "sync_playwright", fake)
    browser.profile("discord").mkdir(parents=True)
    Discord()._start()
    launch = fake().start().chromium.launch_persistent_context
    launch.assert_called_once_with(
        str(browser.profile("discord")), channel="chrome", headless=False, chromium_sandbox=True,
        no_viewport=True, ignore_default_args=["--use-mock-keychain"])


def test_an_open_window_is_reported_before_chrome_starts(tmp_path, monkeypatch):
    """browser.in_use has its own tests, including for a lock left by a crash."""
    monkeypatch.setattr(browser, "in_use", lambda folder: folder == tmp_path)
    d = Discord("http://127.0.0.1:9", tmp_path, headless=True, real_keychain=False)
    with pytest.raises(RuntimeError, match="still open"):
        d.chats()
    assert d._page is None


@pytest.mark.parametrize("text", ["", "  ", "a\nb", "a\u2028b", "x" * 2001, "/nick bob", "s/a/b", "+:smile:"])
def test_refuses_text_that_is_not_one_message(text):
    d = Discord()
    d._open = SAM
    with pytest.raises(NotSent):
        d.send(SAM, text)


@pytest.mark.parametrize("typed, shown, same", [
    ("hi there", "hi  there", True), ("**a** b", "a b", True), ("hi :smile:", "hi 🙂", True),
    ("hello", "hell", False), ("hello", "", False), ("**hello**", "help", False), ("1", "2", False),
    ("well-hello", "we", False), ("look: at 5-6", "look at 5", False), ("nice :D", "nice 😄", True),
    ("[here](http://x.y/z)", "here", True), ("1. milk", "milk", True), ("**", "", False)])
def test_same(typed, shown, same):
    assert _same(typed, shown) is same


def test_importing_the_app_does_not_load_playwright():
    code = "import sys, mini_terminal.app, mini_terminal.discord_dm; sys.exit('playwright' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0


@pytest.mark.parametrize("label, unread, name, kind", [
    ("unread, Sam Lee (direct message), Offline", True, "Sam Lee", "direct"),
    ("Trip, July (group message), 3 Members", False, "Trip, July", "group"),
    ("Club (old group) (group message), 12 Members", False, "Club (old group)", "group"),
    ("Newbie (direct message)", False, "Newbie", "direct"),
    ("A (direct message), B (group message), 2 Members", False, "A (direct message), B", "group")])
def test_chat_labels_seen_on_the_real_page(label, unread, name, kind):
    found = discord_dm.DM_LABEL.match(label)
    assert (bool(found["unread"]), found["name"], found["kind"]) == (unread, name, kind)


@needs_chrome
def test_a_chat_far_down_the_list_opens_without_a_reload(discord, site):
    site.friends = 37
    chats = discord.chats()
    discord.open_chat(chats[-1])
    assert len([p for p in site.seen if p.startswith("/channels")]) == 1
    assert discord.chats() == chats  # though the list was left scrolled to the bottom
