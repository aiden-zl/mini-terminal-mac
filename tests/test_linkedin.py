"""LinkedIn in real Chrome, with a temporary profile and a made-up local page. Never the real site.

What LinkedIn shares with Instagram's backend is tested there; here, that it holds on LinkedIn's kind of page too.
"""
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from playwright import sync_api
from test_instagram import SharedChrome, give_up_after, needs_chrome

from mini_terminal import browser, chat, check, instagram, linkedin
from mini_terminal.dm import Chat, Message, NotSent, NotSignedIn, Unconfirmed
from mini_terminal.linkedin import LinkedIn

PAGE = (Path(__file__).parent / "fixtures" / "linkedin.html").read_bytes()
SAM, GROUP, RITA, AD = (Chat("name:Sam Lee", "Sam Lee", "Sam: See you there", True),
                        Chat("name:Ana Ruiz, Bo Chen", "Ana Ruiz, Bo Chen", "Bo: ok"),
                        Chat("name:Rita Recruiter", "Rita Recruiter", "InMail: A role for you"),
                        Chat("name:Acme Degrees", "Acme Degrees", "Sponsored: Study now"))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def answer(self, status=200, body=b"", **headers):
        self.send_response(status)
        for name, value in {"Content-Type": "text/html; charset=utf-8", **headers}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/favicon.ico":
            return self.answer(404)
        self.server.visits.append(self.path)
        if "mode=signedout" in self.path:
            self.answer(302, Location="/uas/login")
        elif "mode=blocked" in self.path:
            self.answer(999, b"Request denied")  # LinkedIn's own number for this
        else:
            self.answer(body=PAGE if self.path.startswith("/messaging/") else b"<form><input type=password></form>")

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        {"/attempt": self.server.attempts, "/seen": self.server.seen}[self.path].append(body)
        self.answer()


@pytest.fixture(scope="module")
def shared(tmp_path_factory):
    chrome = SharedChrome(tmp_path_factory.mktemp("chrome"))
    yield chrome
    chrome.stop()


@pytest.fixture
def site():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    server.visits, server.attempts, server.seen = [], [], []
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def start(site, tmp_path, shared, monkeypatch):
    opened = []
    monkeypatch.setattr(sync_api, "sync_playwright", shared.sync_playwright)
    monkeypatch.setattr(instagram, "SETTLE", 1.2)

    def go(mode="", timeout=10):
        folder = browser.profile("linkedin")
        assert folder.is_relative_to(tmp_path)
        folder.mkdir(parents=True, exist_ok=True)
        opened.append(LinkedIn(f"http://127.0.0.1:{site.server_port}/messaging/thread/new/?mode={mode}", headless=True, timeout=timeout))
        return opened[-1]
    yield go
    for backend in opened:
        backend.close()


# "sealed": the page keeps everything in a shadow root. "links": its rows have the chat's address.
EACH_PAGE = pytest.mark.parametrize("mode", ["", "sealed"])


@needs_chrome
@EACH_PAGE
def test_reads_chats_and_messages(start, site, mode):
    li = start(mode)
    assert li.chats() == [SAM, GROUP, RITA, AD]
    assert site.seen == []  # listing marks nothing as seen
    assert li.open_chat(SAM) == li.messages() == [
        Message("Sam Lee", "Free Thursday? 🎉", False, "Monday 5:02 PM"), Message("Sam Lee", "Lunch?", False, "Monday 5:02 PM"),
        Message("You", "ok", True, "Today 5:02 PM"), Message("You", "See you there", True, "Today 5:02 PM"),
        Message("Sam Lee", "[not text: see it on LinkedIn]", False, "5:02 PM")]
    assert [(m.sender, m.text) for m in li.open_chat(GROUP)] == [
        ("Ana Ruiz", "hi"), ("LinkedIn", "Bo Chen joined the conversation"), ("Bo Chen", "ok")]
    li.leave()
    li._page.evaluate("arrive('2-bb', 'Bo Chen', 'later')")
    assert site.seen == ["2-aa", "2-bb"]  # not marked as seen once the chat was left
    assert len(site.visits) == 1


@needs_chrome
def test_rows_with_links_are_known_by_them(start):
    li = start("links")
    chats = li.chats()
    assert [c.id for c in chats] == ["2-aa", "2-bb", "2-cc", "2-dd"]
    assert li.open_chat(chats[2]) == [Message("Rita Recruiter", "A role for you", False, "5:02 PM")]


@needs_chrome
@EACH_PAGE
def test_sends_once_and_new_messages_show(start, site, mode):
    li = start(mode)
    li.open_chat(SAM)
    for text in ("ok", "ok"):  # the same words again, and right after one of mine
        li.send(SAM, text)
    assert site.attempts == ["2-aa:ok", "2-aa:ok"]
    li._page.evaluate("root.querySelector('.msg-s-message-list-content') && arrive('2-aa', 'Sam Lee', 'great')")
    assert [(m.text, m.mine) for m in li.messages()[-3:]] == [("ok", True), ("ok", True), ("great", False)]


@needs_chrome
@pytest.mark.parametrize("mode", ["swallow", "fail", "late-fail", "stuck-sending"])
def test_a_send_that_cannot_be_seen_is_never_called_sent(start, site, mode):
    li = start(mode)
    li.open_chat(SAM)
    give_up_after(li, 1)
    with pytest.raises(Unconfirmed):
        li.send(SAM, "hello")
    assert site.attempts == ["2-aa:hello"]


@needs_chrome
@pytest.mark.parametrize("mode", ["button", "late-button"])
def test_nothing_is_typed_or_left_if_enter_would_not_send(start, site, mode):
    li = start(mode)
    li.open_chat(SAM)
    with pytest.raises(NotSent, match="Press Enter to Send"):
        li.send(SAM, "hello")
    assert site.attempts == [] and li._look()["composers"] == [""]


@needs_chrome
def test_an_unknown_new_line_setting_is_not_called_sent(start, site):
    li = start("newline")
    li.open_chat(SAM)
    give_up_after(li, 1)
    with pytest.raises(Unconfirmed):
        li.send(SAM, "hello")
    assert site.attempts == [] and li._look()["composers"] == [""]


@needs_chrome
def test_never_sends_to_another_chat_or_an_ad(start, site):
    li = start()
    with pytest.raises(NotSent):
        li.send(SAM, "no chat is open")
    li.open_chat(SAM)
    with pytest.raises(NotSent, match="isn't the chat open"):
        li.send(RITA, "wrong chat")
    li._page.get_by_text("Rita Recruiter").click()  # the user clicks around in the window
    li._page.locator("h2").get_by_text("Rita Recruiter").wait_for()
    with pytest.raises(NotSent):
        li.send(SAM, "wrong chat")
    with pytest.raises(RuntimeError, match="different chat"):
        li.messages()
    li.open_chat(AD)
    with pytest.raises(NotSent, match="no single message box"):
        li.send(AD, "hello")
    assert site.attempts == []


@needs_chrome
@pytest.mark.parametrize("mode", ["", "sealed"])
def test_a_chat_switched_at_the_last_moment_stops_enter(start, site, monkeypatch, mode):
    li = start(mode)
    li.open_chat(SAM)
    enter = li._enter

    def switch_first(box, guard):
        li._page.evaluate("history.pushState({}, '', '/messaging/thread/2-cc/')")
        enter(box, guard)
    monkeypatch.setattr(li, "_enter", switch_first)
    with pytest.raises(Unconfirmed, match="stopped the Enter key"):
        li.send(SAM, "hello")
    assert site.attempts == []


@needs_chrome
@pytest.mark.parametrize("mode, why", [("relabelled", "check linkedin"), ("noname", "without a name"), ("dialog", "Save time"), ("blocked", "error 999")])
def test_an_unfamiliar_list_is_an_error(start, site, mode, why):
    li = start(mode)
    with pytest.raises(RuntimeError, match=why):
        if mode == "relabelled":
            give_up_after(li, 1)
        li.chats()
    assert len(site.visits) == 1


@needs_chrome
@pytest.mark.parametrize("mode, why", [("wrongchat", "messages didn't appear"), ("nosender", "clear sender"), ("renamed", "may not be yours")])
def test_an_unfamiliar_chat_is_an_error(start, mode, why):
    li = start(mode)
    li.chats()
    if mode == "wrongchat":
        give_up_after(li, 1)
    with pytest.raises(RuntimeError, match=why):
        li.open_chat(SAM)
    with pytest.raises(NotSent):
        li.send(SAM, "hello")


@needs_chrome
def test_two_people_with_one_name_are_never_guessed(start, site):
    li = start("duplicate")
    with pytest.raises(RuntimeError, match="Several chats are named Sam Lee.*on LinkedIn"):
        li.open_chat(li.chats()[0])
    assert site.seen == []


@needs_chrome
def test_a_chat_opened_by_the_site_is_left(start):
    li = start("lands")
    assert li.chats()[0] == SAM and not li._in_chat()
    li.close()
    with pytest.raises(RuntimeError, match="closed its window"):
        start("lands-always").chats()


@needs_chrome
@pytest.mark.parametrize("mode", ["signedout", "captcha", "challenge-after-send"])
def test_a_sign_in_or_check_stops_for_good(start, site, mode):
    li = start(mode)
    with pytest.raises(NotSignedIn, match="LinkedIn is asking you to sign in.*login linkedin"):
        li.chats()
        li.open_chat(SAM)
        li.send(SAM, "hello")
    visits = len(site.visits)
    with pytest.raises(NotSignedIn):
        li.chats()
    assert len(site.visits) == visits and li._context is None


def test_never_signed_in_starts_nothing(site):
    with pytest.raises(NotSignedIn, match="login linkedin"):
        LinkedIn().chats()


def test_the_app_knows_it_by_its_own_name(monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "mini_terminal.linkedin", linkedin)
    made = chat.load("linkedin")
    assert isinstance(made, LinkedIn) and made.url == browser.SITES["linkedin"] and made.folder == browser.profile("linkedin")
    assert browser.name("linkedin") == made.NAME == chat.BACKENDS["linkedin"][1]


@needs_chrome
@pytest.mark.parametrize("mode, bad", [("", False), ("sealed", False), ("relabelled", True), ("noname", True), ("no-new-link", True), ("lands-always", True)])
def test_the_check_reports_what_holds_and_nothing_private(start, site, mode, bad):
    li = start(mode, timeout=1.5 if bad else 10)
    said = check.text(li.NAME, check.look(li))
    assert ("\nNO " in said) == bad and len(site.visits) == 1 and site.attempts == []
    assert not any(word in said for word in ("Sam", "Ana", "Rita", "Acme", "2-aa", "See you", "127.0.0.1"))
    if mode == "sealed":
        assert "sealed part of the page: 1" in said


@needs_chrome
def test_one_other_person_in_a_group_is_never_taken_for_the_user(start):
    li = start("renamed")  # nothing marks other people's messages any more, and only one of them has written
    li.chats()
    li._page.evaluate("said['2-bb'] = [['Ana Ruiz', false, 'hi']]")
    with pytest.raises(RuntimeError, match="may not be yours"):
        li.open_chat(GROUP)


@needs_chrome
def test_words_typed_in_chrome_meanwhile_are_kept(start, site, monkeypatch):
    li = start()
    li.open_chat(SAM)
    enter = li._enter

    def then_type(*args):
        enter(*args)
        li._page.wait_for_function("!document.querySelector('[role=textbox]').textContent")
        li._page.evaluate("document.querySelector('[role=textbox]').textContent = 'and one more'")
    monkeypatch.setattr(li, "_enter", then_type)
    li.send(SAM, "hello")
    assert site.attempts == ["2-aa:hello"] and li._look()["composers"] == ["and one more"]
