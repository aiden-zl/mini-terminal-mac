"""Real Chrome, a temporary profile and a made-up local page. Never the real site."""
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
from playwright import sync_api

from mini_terminal import browser, instagram
from mini_terminal.dm import Chat, Message, NotSent, NotSignedIn, Unconfirmed
from mini_terminal.instagram import Instagram

PAGE = (Path(__file__).parent / "fixtures" / "instagram.html").read_bytes()
SAM = Chat("101", "Sam Lee", "See you there", True)
REAL_PLAYWRIGHT = sync_api.sync_playwright
needs_chrome = pytest.mark.skipif(not browser.CHROME.exists(), reason="Google Chrome isn't installed")


class Site(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.visits, self.attempts, self.cookies, self.posts = [], [], [], []

    def url(self, mode=""):
        return f"http://127.0.0.1:{self.server_port}/direct/inbox/?mode={mode}"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status=200, body=b"", **headers):
        self.send_response(status)
        for name, value in {"Content-Type": "text/html; charset=utf-8", **headers}.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/favicon.ico":
            return self.reply(404)
        self.server.visits.append(self.path)
        self.server.cookies.append(self.headers.get("Cookie", ""))
        if "mode=signedout" in self.path:
            self.reply(302, Location="/accounts/login/")
        elif "mode=blocked" in self.path:
            self.reply(429, b"Too many requests")
        elif "mode=refused" in self.path:
            self.reply(429)
        elif self.path.startswith("/direct/"):
            self.reply(body=PAGE)
        elif self.path == "/set-cookie":
            self.reply(body=b"<script>fetch('/saved')</script>", Set_Cookie="session=fake; Max-Age=9999; Path=/")
        else:
            self.reply(body=b"<form><input type=password></form>")

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        self.server.posts.append(self.path)
        if self.path == "/attempt":
            self.server.attempts.append(body)
        self.reply()


class SharedChrome:
    """One real Chrome in which each "launch" is a clean tab.

    It stands in for Playwright only, so the backend's own code for starting, loading,
    reading and closing still runs in full.
    """

    def __init__(self, folder):
        self.folder, self.playwright, self.context = folder, None, None

    def sync_playwright(self):
        chromium = SimpleNamespace(launch_persistent_context=self.launch)
        return SimpleNamespace(start=lambda: SimpleNamespace(chromium=chromium, stop=lambda: None))

    def launch(self, folder, **options):
        if not self.context:
            self.playwright = REAL_PLAYWRIGHT().start()
            self.context = self.playwright.chromium.launch_persistent_context(self.folder, **options)
        # Chrome's own first tab stays open, because Chrome may quit without one.
        return SimpleNamespace(pages=[], new_page=self.context.new_page, close=self.close_tabs)

    def close_tabs(self):
        for page in self.context.pages[1:]:
            page.close()
        self.context.clear_cookies()

    def stop(self):
        if self.context:
            self.context.close()
            self.playwright.stop()
        self.playwright = self.context = None


@pytest.fixture(scope="module")
def shared(tmp_path_factory):
    chrome = SharedChrome(tmp_path_factory.mktemp("chrome"))
    yield chrome
    chrome.stop()


@pytest.fixture(autouse=True)
def settle(monkeypatch):
    """A shorter wait, still well above the fixture's 0.5 s. Returns the real one."""
    real = instagram.SETTLE
    monkeypatch.setattr(instagram, "SETTLE", 1.2)
    return real


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setenv("MINI_TERMINAL_HOME", str(tmp_path))
    server = Site()
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def start(site, tmp_path, shared, monkeypatch):
    """Make a backend for one of the fixture's scenarios, in a tab of the shared Chrome."""
    opened = []
    monkeypatch.setattr(sync_api, "sync_playwright", shared.sync_playwright)

    def go(mode="", timeout=10):  # reached only on failure; see give_up_after
        assert browser.profile("instagram").is_relative_to(tmp_path)
        browser.profile("instagram").mkdir(parents=True, exist_ok=True)
        opened.append(Instagram(site.url(mode), headless=True, timeout=timeout))
        return opened[-1]

    yield go
    for backend in opened:
        backend.close()


@pytest.fixture
def start_alone(start, shared, monkeypatch):
    """The same, but each backend starts and closes a Chrome of its own, on its own profile."""
    shared.stop()  # Playwright allows one per thread
    monkeypatch.setattr(sync_api, "sync_playwright", REAL_PLAYWRIGHT)
    return start


def give_up_after(ig, seconds):
    """Shorten the wait just before a step that must time out, once Chrome has started."""
    with ig._site(start=True):
        ig.timeout = seconds


@needs_chrome
def test_reads_chats_and_messages(start, site):
    ig = start()
    assert ig.chats() == [SAM, Chat("102", "Book Club", "Ana: chapter 3"), Chat("103", "You Jin", "ok")]
    day = "Yesterday 5:02 PM"
    messages = [Message("Sam Lee", "Free\nThursday? 🎉", False, day), Message("You", "ok", True, day),
                Message("You", "See you there", True, day),
                Message("Sam Lee", "[not text: see it on Instagram]", False, day)]
    assert ig.open_chat(SAM) == messages
    assert ig.messages() == messages
    # A friend whose name starts with "You" is not me.
    assert ig.open_chat(ig.chats()[2]) == [Message("You Jin", "ok"), Message("You Jin", "yes")]
    assert len(site.visits) == 1  # the site is loaded once, never polled or reloaded


@needs_chrome
def test_sends_once_even_when_the_same_text_was_sent_before(start, site):
    ig = start("late")
    ig.open_chat(ig.chats()[0])
    ig.send(SAM, "ok")
    assert site.attempts == ["101:ok"]
    assert [m.text for m in ig.messages() if m.mine] == ["ok", "See you there", "ok"]


@needs_chrome
@pytest.mark.parametrize("mode", ["swallow", "vanish", "fail", "inside-fail", "below-fail", "picture-fail", "remove"])
def test_unconfirmed_send_raises_and_never_retries(start, site, mode, settle, monkeypatch):
    if mode == "fail":
        monkeypatch.setattr(instagram, "SETTLE", settle)
    ig = start(mode)
    ig.open_chat(ig.chats()[0])
    give_up_after(ig, 1)
    with pytest.raises(Unconfirmed):
        ig.send(SAM, "hello")
    assert site.attempts == ["101:hello"]


@needs_chrome
def test_security_check_after_sending(start, site):
    ig = start("challenge-after-send")
    ig.open_chat(ig.chats()[0])
    with pytest.raises(NotSignedIn, match="security check") as e:
        ig.send(SAM, "hello")
    assert not isinstance(e.value, NotSent)
    assert site.attempts == ["101:hello"]


@needs_chrome
def test_refuses_to_send_to_any_other_chat(start, site):
    ig = start()
    sam, club, _ = ig.chats()
    with pytest.raises(NotSent):
        ig.send(sam, "no chat is open")
    ig.open_chat(sam)
    with pytest.raises(NotSent, match="Book Club isn't the chat open"):
        ig.send(club, "wrong chat")
    ig._page.get_by_text("Book Club").click()  # the user clicks around in the window
    ig._page.get_by_role("heading", name="Book Club").wait_for()
    with pytest.raises(NotSent):
        ig.send(sam, "wrong chat")
    with pytest.raises(RuntimeError, match="different chat"):
        ig.messages()
    for text in ("", "  ", "two\nlines", "two\u2028lines"):
        with pytest.raises(NotSent):
            ig.send(club, text)
    assert site.attempts == []


@needs_chrome
@pytest.mark.parametrize("mode, why", [("draft", "unfinished message"), ("autocorrect", "changed while")])
def test_message_box_must_hold_exactly_the_message(start, site, mode, why):
    ig = start(mode)
    ig.open_chat(ig.chats()[0])
    with pytest.raises(NotSent, match=why):
        ig.send(SAM, "hello")
    assert site.attempts == []


@needs_chrome
def test_waits_for_the_new_chat_instead_of_returning_the_old_one(start):
    ig = start("slow")
    sam, club, _ = ig.chats()
    ig.open_chat(sam)
    assert ig.open_chat(club) == [Message("Ana", "chapter 3")]


@needs_chrome
def test_rows_without_links_work_unless_names_repeat(start):
    ig = start("nolinks")
    sam, club, _ = ig.chats()
    assert sam.id == "name:Sam Lee"
    assert ig.open_chat(club) == [Message("Ana", "chapter 3")]
    ig.close()
    ig = start("duplicate")
    with pytest.raises(RuntimeError, match="Several chats are named Sam Lee"):
        ig.open_chat(ig.chats()[0])
    assert ig.open_chat(ig.chats()[1]) == [Message("Ana", "chapter 3")]


@needs_chrome
def test_a_long_list_is_read_by_scrolling_but_never_made_to_load_more(start, site):
    """The site draws only the rows in view, and loads older chats once the last row shows."""
    ig = start("long")
    chats = ig.chats()
    assert [c.name for c in chats] == ["Sam Lee", "Book Club", "You Jin", *(f"Friend {i}" for i in range(12))]
    assert chats.cut and chats[0].unread and ig._look()["list"]["at"] == 0
    for chat in (chats[14], chats[7], chats[0]):
        ig.open_chat(chat)
        assert ig._look()["panes"] == [chat.name]
    assert ig.chats() == chats
    ig._page.wait_for_timeout(200)  # for a report still on its way
    assert set(site.posts) <= {"/seen"} and len(site.visits) == 1


@needs_chrome
def test_a_name_that_repeats_out_of_view_is_refused(start, site):
    ig = start("long-duplicate")
    with pytest.raises(RuntimeError, match="Several chats are named Sam Lee"):
        ig.open_chat(ig.chats()[0])
    assert "/seen" not in site.posts


@needs_chrome
def test_a_list_that_stops_drawing_is_said_to_be_cut(start):
    chats = start("long-stuck").chats()
    assert len(chats) == 7 and chats.cut
    assert not start().chats().cut


@needs_chrome
def test_older_chats_load_when_asked_and_can_be_opened(start, site):
    ig = start("long-older")
    first = ig.chats()
    assert len(first) == 15 and first.older
    ig._page.wait_for_timeout(500)
    assert ig.chats() == first  # listing them made the site load nothing
    found = ig.older(lambda c: c.name == "Older 2 13")
    assert len(found) == 35 and found.older and found[:15] == first  # one batch was enough
    everyone = ig.older()
    assert [c.name for c in everyone[35:]] == [f"Older 1 {i}" for i in range(20)]
    assert not everyone.older and not everyone.cut
    ig._page.wait_for_timeout(200)
    assert "/seen" not in site.posts
    ig.open_chat(everyone[50])
    assert ig._look()["panes"] == ["Older 1 15"]
    ig._load_home()  # the page forgets them, but the chat can still be opened
    ig.open_chat(everyone[30])
    assert ig._look()["panes"] == ["Older 2 15"]


@needs_chrome
def test_chats_that_move_while_older_ones_load_are_listed_once(start):
    ig = start("long-older-moves")
    ig.chats()
    names = [c.name for c in ig.older()]
    assert len(names) == len(set(names)) == 55


@needs_chrome
def test_a_site_that_loads_no_older_chats_is_asked_once(start, site):
    ig = start("long", timeout=2)
    chats = ig.chats()
    began = time.monotonic()
    again = ig.older()
    assert again == chats and again.older and time.monotonic() - began < 5


@needs_chrome
def test_a_security_check_while_loading_older_chats_stops_everything(start, site):
    ig = start("long-older-challenge")
    ig.chats()
    with pytest.raises(NotSignedIn):
        ig.older()
    visits = len(site.visits)
    with pytest.raises(NotSignedIn):
        ig.older()
    assert len(site.visits) == visits


@needs_chrome
def test_leaving_a_chat_uses_the_one_link_that_shows_the_list(start, site):
    ig = start()
    ig.open_chat(ig.chats()[0])
    assert len(ig.chats()) == 3
    ig._page.wait_for_timeout(200)
    assert set(site.posts) <= {"/seen"}


@needs_chrome
@pytest.mark.parametrize("mode, sender", [("unnamed", "ana"), ("nosender", "Someone")])
def test_a_message_without_a_name_above_it_shows_the_username(start, mode, sender):
    ig = start(mode)
    assert ig.open_chat(ig.chats()[1]) == [Message(sender, "chapter 3")]


@needs_chrome
def test_a_name_above_an_earlier_message_goes_for_the_later_ones(start):
    ig = start()
    ig.open_chat(ig.chats()[1])
    ig._page.evaluate("mode = 'unnamed'; arrive('102', 'Ana', 'and 4'); arrive('102', 'Bo', 'ok')")
    assert ig.messages() == [Message("Ana", "chapter 3"), Message("Ana", "and 4"), Message("bo", "ok")]


@needs_chrome
def test_a_friend_shown_as_you_is_not_the_user(start):
    ig = start()
    ig.open_chat(ig.chats()[1])
    ig._page.evaluate("""() => { const row = message(document.querySelector('.pane'), ['Zoe sent', 'hi']);
        row.querySelector('span[dir]').textContent = 'You'; }""")
    assert ig.messages()[-1] == Message("zoe", "hi")


@needs_chrome
@pytest.mark.parametrize("mode, why", [
    ("empty", "no chats appeared"), ("relabelled", "no chats appeared"), ("noname", "without a name"),
    ("dialog", "Turn on Notifications"), ("blocked", "error 429"), ("refused", "Instagram refused")])
def test_unfamiliar_inbox_is_an_error(start, mode, why):
    ig = start(mode)
    with pytest.raises(RuntimeError, match=why):
        if mode in ("empty", "relabelled"):
            give_up_after(ig, 1)
        ig.chats()


@needs_chrome
@pytest.mark.parametrize("mode, why", [
    ("stuck", "messages didn't appear"), ("wrongchat", "messages didn't appear"),
    ("swapped", "without a clear sender")])
def test_unfamiliar_chat_is_an_error(start, mode, why):
    ig = start(mode)
    sam = ig.chats()[0]
    if mode in ("stuck", "wrongchat"):
        give_up_after(ig, 1)
    with pytest.raises(RuntimeError, match=why):
        ig.open_chat(sam)
    with pytest.raises(NotSent):
        ig.send(sam, "hello")


@needs_chrome
@pytest.mark.parametrize("mode", ["signedout", "late-login", "captcha"])
def test_login_or_security_check_stops_for_good(start_alone, site, mode):
    ig = start_alone(mode)
    with pytest.raises(NotSignedIn, match="mt login instagram"):
        ig.chats()
    visits = len(site.visits)
    with pytest.raises(NotSignedIn):
        ig.chats()
    assert len(site.visits) == visits
    assert ig._context is None  # Chrome is closed, so `mt login` can use the profile


def test_a_friend_named_you_is_refused(site):
    with pytest.raises(RuntimeError, match="can't tell your messages apart"):
        Instagram(site.url()).open_chat(Chat("1", "You"))


def test_never_signed_in_starts_nothing(site):
    with pytest.raises(NotSignedIn, match="mt login instagram"):
        Instagram(site.url()).chats()
    assert site.visits == []


@needs_chrome
def test_profile_open_elsewhere(start_alone, site, monkeypatch):
    first = start_alone()
    first.chats()
    assert browser.in_use(browser.profile("instagram"))
    with monkeypatch.context() as patch, pytest.raises(RuntimeError, match="Close the other DM app first"):
        patch.setattr(browser, "in_use", lambda folder: False)
        Instagram(site.url(), headless=True).chats()  # from the same thread
    # From another thread, as Playwright allows one instance per thread.
    def second():
        try:
            Instagram(site.url(), headless=True).chats()
        except RuntimeError as e:
            errors.append(str(e))
    errors = []
    for check in (browser.in_use, lambda folder: False):  # then rely on Chrome's own refusal
        monkeypatch.setattr(browser, "in_use", check)
        thread = threading.Thread(target=second)
        thread.start()
        thread.join()
    assert len(errors) == 2 and all("window is still open" in e for e in errors)
    assert len(site.visits) == 1


def test_lock_left_by_a_crash_is_ignored(tmp_path):
    gone = subprocess.Popen(["true"])
    gone.wait()
    assert not browser.in_use(tmp_path)
    (tmp_path / "SingletonLock").symlink_to(f"some-host.local-{gone.pid}")
    assert not browser.in_use(tmp_path)


@needs_chrome
def test_closed_window_and_close(start_alone):
    ig = start_alone()
    ig.chats()
    ig._context.close()
    with pytest.raises(RuntimeError, match="window was closed"):
        ig.messages()
    ig.leave()  # harmless, and like these it doesn't start Chrome again
    with pytest.raises(RuntimeError, match="window is closed"):
        ig.messages()
    with pytest.raises(NotSent):
        ig.send(SAM, "hello")
    assert ig._page is None
    assert ig.chats()
    ig.close()
    ig.close()


@needs_chrome
def test_sign_in_saved_by_ordinary_chrome_is_readable(start_alone, site):
    ig = start_alone()
    folder = browser.profile("instagram")
    chrome = subprocess.Popen(
        [str(browser.CHROME), "--headless", f"--user-data-dir={folder}", "--no-first-run",
         "--no-default-browser-check", f"http://127.0.0.1:{site.server_port}/set-cookie"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        # Chrome has stored the cookie once it sends it back. Quitting earlier can lose it.
        end = time.monotonic() + 30
        while ("/saved", "session=fake") not in zip(site.visits, site.cookies):
            assert time.monotonic() < end, "Chrome never stored the cookie"
            time.sleep(0.02)
    finally:
        chrome.send_signal(signal.SIGTERM)
        chrome.wait(30)
    ig.chats()
    assert site.cookies[-1] == "session=fake"


def test_importing_does_not_load_playwright():
    code = "import sys, mini_terminal.instagram; sys.exit('playwright' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0
