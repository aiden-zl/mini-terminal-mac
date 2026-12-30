"""The real app with both real backends, against local fixture pages in real Chrome."""
import asyncio
import os
import subprocess
import sys
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from textual import events
from textual.widgets import Input, OptionList, Static

from mini_terminal import app as app_module
from mini_terminal import browser, discord_dm, instagram
from mini_terminal.app import MiniTerminal

pytestmark = pytest.mark.skipif(not browser.CHROME.exists(), reason="Google Chrome isn't installed")
PAGES = {site: (Path(__file__).parent / "fixtures" / f"{site}.html").read_text() for site in browser.SITES}
SITES = ("instagram", "discord")
both = pytest.mark.parametrize("site", SITES)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        server = self.server
        if self.path == "/favicon.ico":
            body = ""
        elif server.hang:
            server.hang.touch()
            time.sleep(30)
            return
        elif server.offline:
            self.connection.close()
            return
        elif self.path.startswith("/accounts/"):
            body = "<form><input type=password></form>"
        else:
            server.loads.append(self.path)
            body = PAGES[server.site].replace("__MODE__", server.mode).replace("__FRIENDS__", str(server.friends))
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode())

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        (self.server.seen if self.path == "/seen" else self.server.attempts).append(body)
        self.send_response(200)
        self.end_headers()


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, site):
        super().__init__(("127.0.0.1", 0), Handler)
        self.site, self.mode, self.offline, self.hang = site, "", False, None  # hang: a file made when a page is asked for, which then never comes
        self.friends = 3  # extra Discord chats; 37 makes its list long enough to scroll
        self.loads, self.seen, self.attempts = [], [], []  # page loads, chats marked seen, Enter presses

    def handle_error(self, request, client_address):
        pass  # Chrome closing mid-request

    def backend(self):
        base = f"http://127.0.0.1:{self.server_port}"
        if self.site == "instagram":
            made = instagram.Instagram(f"{base}/direct/inbox/?mode={self.mode}", headless=True, timeout=10)
            assert made.url.startswith("http://127.0.0.1:")
        else:
            made = discord_dm.Discord(base, headless=True, real_keychain=False, timeout=10, confirm_timeout=10)
            assert made.base.startswith("http://127.0.0.1:")
        return made


@pytest.fixture
def servers(monkeypatch, tmp_path):
    made = {site: Server(site) for site in SITES}
    for site, server in made.items():
        browser.profile(site).mkdir(parents=True)
        assert browser.profile(site).is_relative_to(tmp_path)
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    monkeypatch.setitem(sys.modules, "mini_terminal.instagram",
                        types.SimpleNamespace(Instagram=made["instagram"].backend))
    monkeypatch.setitem(sys.modules, "mini_terminal.discord_dm",
                        types.SimpleNamespace(Discord=made["discord"].backend))
    monkeypatch.setattr(app_module, "POLL_SECONDS", 0.2)
    monkeypatch.setattr(instagram, "SETTLE", 0.5)  # its real value is used in test_instagram.py
    yield made
    for server in made.values():
        server.shutdown()
        server.server_close()


class Driver:
    def __init__(self, app, pilot):
        self.app, self.pilot = app, pilot

    box = property(lambda self: self.app.query_one(Input))
    text = property(lambda self: str(self.app.query_one("#text", Static).render()))
    status = property(lambda self: str(self.app.query_one("#status", Static).render()))

    async def type(self, line):
        self.box.value = line
        await self.pilot.press("enter")
        await self.pilot.pause()

    async def until(self, condition):
        end = time.monotonic() + 20
        while not condition():
            assert time.monotonic() < end, f"timed out; status={self.status!r} text={self.text!r}"
            await self.pilot.pause(0.02)

    async def list(self, site):
        await self.type(f"open {site}")
        await self.until(self.app.list_showing)

    async def open(self, line="1"):
        await self.type(line)
        await self.until(lambda: self.app.chat_ready)

    async def page(self, call):
        """Run call(playwright page) on the thread that owns it, after everything queued so far."""
        got = []
        self.app.worker(self.app.opened).run(lambda b: call(b._page), lambda *result: got.append(result))
        await self.until(lambda: got)
        assert got[0][1] is None, got[0][1]
        return got[0][0]

    async def arrive(self, author, text, chat_id="101"):
        await self.page(lambda p: p.evaluate("a => window.arrive(...a)", [chat_id, author, text]))


def drive(test):
    async def go():
        app = MiniTerminal()
        async with app.run_test(size=(100, 30)) as pilot:
            await test(Driver(app, pilot))
        for w in app.workers_dm.values():  # the app itself waits 5 s at most
            await asyncio.to_thread(w.thread.join, 30)
            assert not w.thread.is_alive()
    asyncio.run(go())


@both
def test_list_open_receive_send_back_and_reopen(servers, site):
    server = servers[site]
    server.friends = 37

    async def go(d):
        await d.list(site)
        rows = [str(d.app.query_one(OptionList).get_option_at_index(i).prompt) for i in range(2)]
        assert "*" in rows[0] and "Sam Lee" in rows[0] and "*" not in rows[1]
        assert server.seen == []
        await d.open()
        assert "You" in d.text and "Sam Lee" in d.text and server.seen == ["101"]
        await d.arrive("Sam Lee", "new while open")
        await d.until(lambda: "new while open" in d.text)
        await d.type("hello Sam")
        await d.until(lambda: "Sent to Sam Lee" in d.status)
        await d.until(lambda: "hello Sam" in d.text)
        assert server.attempts == ["101:hello Sam"] and d.box.value == ""
        await d.type("/back")
        assert d.app.list_showing()
        before = len(server.seen)
        await d.arrive("Sam Lee", "new after leaving")  # must not be marked seen
        assert len(server.seen) == before
        await d.type("refresh")
        await d.until(d.app.list_showing)
        assert len(server.seen) == before
        await d.open("2")
        assert server.seen[before:] == ["102"]
        await d.type("/back")
        await d.open("1")
        await d.type("/refresh")
        await d.until(lambda: d.app.chat_ready)
        assert len(server.loads) == 1  # one page load for all of that
    drive(go)


@both
def test_leaving_without_a_link_loads_the_page_once(servers, site):
    server = servers[site]
    server.mode = "no-friends" if site == "discord" else "no-inbox-link"

    async def go(d):
        await d.list(site)
        await d.open()
        await d.type("/back")
        await d.arrive("Sam Lee", "after leaving")
        assert server.seen == ["101"] and len(server.loads) == 2
        await d.open("2")
        assert len(server.loads) == 2
    drive(go)


@both
def test_a_chat_the_site_opened_by_itself_is_left(servers, site):
    server = servers[site]
    server.mode = "lands"

    async def go(d):
        await d.list(site)
        before = len(server.seen)
        await d.arrive("Sam Lee", "hi")
        assert len(server.seen) == before
    drive(go)


@both
def test_a_chat_that_cannot_be_left_closes_chrome(servers, site, monkeypatch):
    monkeypatch.setattr(browser, "LEAVE_WAIT", 0.3)  # the fixture leaves in 0.05 s, or never
    servers[site].mode = "lands-always"

    async def go(d):
        await d.type(f"open {site}")
        await d.until(lambda: "Couldn't load" in d.text)
        assert "couldn't leave" in d.text.lower()
        assert d.app.worker(site).backend._page is None
    drive(go)


@both
def test_going_back_before_the_chat_has_opened(servers, site):
    server = servers[site]

    async def go(d):
        await d.list(site)
        await d.type("1")
        await d.pilot.pause(0.05)
        await d.type("/back")
        await d.arrive("Sam Lee", "hi")
        assert server.seen in ([], ["101"])  # opened at most once, and nothing seen after leaving
        await d.open("2")
        assert server.seen[-1] == "102" and "Not" not in d.status
    drive(go)


@both
def test_unconfirmed_send(servers, site):
    server = servers[site]
    server.mode = "swallow"

    async def go(d):
        await d.list(site)
        await d.open()
        backend = d.app.worker(site).backend
        backend.timeout = backend.confirm_timeout = 0.7  # it must time out; the wrong result shows at once
        await d.type("are you there")
        await d.until(lambda: "Not confirmed" in d.status)
        assert server.attempts == ["101:are you there"]
        assert d.box.value == "are you there" and "! Not confirmed as sent" in d.text
        assert "UNCONFIRMED" not in d.status and d.status.count("Check") == 1
        d.box.value = ""
        await d.type("/back")
        await d.open()  # the page is still usable and holds no leftover draft
        assert await d.page(lambda p: p.get_by_role("textbox").inner_text()) == ""
        assert server.attempts == ["101:are you there"]
    drive(go)


@both
def test_a_refused_send_is_reported_as_not_sent(servers, site):
    servers[site].mode = "draft"

    async def go(d):
        await d.list(site)
        await d.open()
        await d.type("hello")
        await d.until(lambda: "Not sent" in d.status)
        assert "Not confirmed" not in d.status + d.text and "may" not in d.status
        assert d.box.value == "hello" and servers[site].attempts == []
        await d.pilot.press("escape")
        await d.open()
        assert d.status == "The text below hasn't been sent." and d.box.value == "hello"
    drive(go)


@both
def test_sign_in_page(servers, site):
    servers[site].mode = "login" if site == "discord" else "late-login"

    async def go(d):
        await d.type(f"open {site}")
        await d.until(lambda: "mt login" in " ".join(d.text.split()))
        assert " ".join(d.text.split()).count("mt login") == 1
        loads = len(servers[site].loads)
        await d.pilot.pause(0.5)
        assert len(servers[site].loads) == loads and d.app.worker(site).backend is None
    drive(go)


@both
def test_security_check_after_sending(servers, site):
    servers[site].mode = "captcha" if site == "discord" else "challenge-after-send"

    async def go(d):
        await d.list(site)
        await d.open()
        await d.type("hello")
        await d.until(lambda: "mt login" in " ".join(d.text.split()))
        assert "Not confirmed" in d.status and len(servers[site].attempts) == 1
    drive(go)


def test_switching_sites_and_back(servers):
    async def go(d):
        for site in ("instagram", "discord", "instagram"):
            await d.list(site)
            await d.open()
            assert d.app.query_one("#title", Static).render().plain == f"{site} / Sam Lee"
            await d.type("/close")
        assert [len(servers[s].loads) for s in SITES] == [2, 1]
    drive(go)


@both
def test_refresh_works_after_a_failed_load_and_a_closed_window(servers, site):
    server = servers[site]
    server.offline = True

    async def go(d):
        await d.type(f"open {site}")
        await d.until(lambda: "Couldn't load" in d.text)
        assert "ERR_" not in d.text and "goto" not in d.text
        server.offline = False
        await d.type("refresh")
        await d.until(d.app.list_showing)
        await d.open()
        with_page = d.app.worker(site)
        with_page.run(lambda b: b._context.close(), lambda *_: None)  # the user quits Chrome
        await d.until(lambda: "Stopped checking" in d.status)
        await d.type("/refresh")
        await d.until(lambda: d.app.chat_ready)
        assert len(server.attempts) == 0
    drive(go)


@both
def test_quitting_mid_send(servers, site):
    server = servers[site]
    server.mode = "slow" if site == "discord" else "slow-send"

    async def go(d):
        await d.list(site)
        await d.open()
        await d.type("last words")
        await d.until(lambda: server.attempts)
        await d.type("/quit")
        assert "Still sending to Sam Lee" in d.status and d.app.is_running
        await d.type("/quit")
    drive(go)
    assert server.attempts == ["101:last words"]


@both
@pytest.mark.parametrize("hangs", ["send", "load"])
def test_quitting_while_the_site_hangs_leaves_nothing_running(servers, site, hangs, tmp_path):
    """In its own process, because the app gives a stuck send 5 s, or a page 1 s, and then exits anyway."""
    server = servers[site]
    asked = tmp_path / "asked"
    server.hang = asked if hangs == "load" else None
    server.mode = "never" if site == "discord" else "swallow"
    code = """if True:
        import asyncio, pathlib, sys, time, types
        from mini_terminal import app, discord_dm, instagram
        site, url, hangs, asked = sys.argv[1:]
        make = (lambda: instagram.Instagram(url, headless=True)) if site == "instagram" else (
            lambda: discord_dm.Discord(url, headless=True, real_keychain=False))
        name = {"instagram": "Instagram", "discord": "Discord"}[site]
        module = "mini_terminal." + ("instagram" if site == "instagram" else "discord_dm")
        sys.modules[module] = types.SimpleNamespace(**{name: make})

        async def go():
            a = app.MiniTerminal()
            async with a.run_test() as pilot:
                async def enter(text, ready):
                    a.query_one("#command").value = text
                    await pilot.press("enter")
                    while not ready():
                        await pilot.pause(0.05)
                global start
                if hangs == "load":
                    await enter("open " + site, pathlib.Path(asked).exists)
                    start = time.monotonic()
                    await enter("quit", lambda: True)
                    return
                await enter("open " + site, a.list_showing)
                await enter("1", lambda: a.chat_ready)
                await enter("last words", lambda: a.sending)
                await pilot.pause(1)
                await enter("/quit", lambda: True)
                assert a.is_running
                start = time.monotonic()
                await enter("/quit", lambda: True)
        asyncio.run(go())
        print(time.monotonic() - start)
    """
    url = f"http://127.0.0.1:{server.server_port}" + ("/direct/inbox/?mode=swallow" if site == "instagram" else "")
    done = subprocess.run([sys.executable, "-c", code, site, url, hangs, str(asked)], capture_output=True, text=True, timeout=60,
                          env={**os.environ, "MINI_TERMINAL_HOME": str(tmp_path)})
    assert done.returncode == 0, done.stderr
    if hangs == "load":
        assert float(done.stdout) < 3 and asked.exists() and not server.attempts
    else:
        assert float(done.stdout) < 8 and server.attempts == ["101:last words"]
    end = time.monotonic() + 10
    while str(tmp_path) in subprocess.run(["ps", "-axo", "args"], capture_output=True, text=True).stdout:
        assert time.monotonic() < end, "Chrome is still running"
        time.sleep(0.2)


@pytest.mark.parametrize("text, kept", [("one\ntwo", ""), ("one\r\ntwo\n", ""), ("one\u2028two", ""),
                                        ("\n\none\n\n\ntwo", ""), ("just one\n", "just one"), ("\n", "")])
def test_part_of_a_paste_is_never_kept(servers, text, kept):
    async def go(d):
        for paste in ("event", "clipboard"):
            d.box.value = "typed "
            d.box.cursor_position = 6
            if paste == "event":
                d.box.post_message(events.Paste(text))
            else:
                d.app._clipboard = text
                d.box.action_paste()
            await d.pilot.pause()
            await d.pilot.pause()
            assert d.box.value == "typed " + kept
            assert ("Not pasted" in d.status) == (kept == "" and text != "\n")
            d.app.say("")
    drive(go)
