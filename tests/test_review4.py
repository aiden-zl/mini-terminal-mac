"""Review 4: problems found in the Discord, Instagram, Chrome and calendar code by someone who didn't write it.

Each test states what should happen and fails today, except the few unmarked ones at the end, which show that
the stand-ins behave. Only made-up pages on this computer are used, in a throwaway Chrome profile.
"""
import signal
import threading
import time
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import calendar_rows
import pytest
from playwright import sync_api
from test_instagram import SharedChrome
from test_properties import local_zone

from mini_terminal import browser, cal, config, instagram
from mini_terminal.discord_dm import Discord
from mini_terminal.dm import Chat, NotSent, NotSignedIn, Unconfirmed
from mini_terminal.instagram import Instagram

FIXTURES = Path(__file__).parent / "fixtures"
# "let" so that a test can change what the page does between two messages.
PAGES = {"discord": (FIXTURES / "discord.html").read_text().replace("const MODE", "let MODE"),
         "instagram": (FIXTURES / "instagram.html").read_text()}
SAM, TRIP = Chat("101", "Sam Lee"), Chat("102", "Trip, July")
needs_chrome = pytest.mark.skipif(not browser.CHROME.exists(), reason="Google Chrome isn't installed")


def problem(why):
    return pytest.mark.xfail(strict=True, raises=AssertionError, reason=why)


def sure(happened):
    """The test's own setup must work. Not an assert, which an xfail would take for the problem itself."""
    if not happened:
        raise RuntimeError("this test no longer reaches what it checks")


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.mode, self.friends, self.status = "", 3, 200
        self.visits, self.attempts, self.touched = [], [], []


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if not self.path.startswith(("/channels", "/direct")):
            return self.answer(404, "")
        self.server.visits.append(self.path)
        if self.server.status != 200:
            return self.answer(self.server.status, "<p>Slow down")
        page = PAGES["discord" if self.path.startswith("/channels") else "instagram"]
        self.answer(200, page.replace("__MODE__", self.server.mode).replace("__FRIENDS__", str(self.server.friends)))

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        {"/attempt": self.server.attempts, "/touched": self.server.touched}.get(self.path, []).append(body)
        self.answer(200, "")

    def answer(self, status, body):
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *args):
        pass


class Chrome(SharedChrome):
    def launch(self, folder, **options):
        window = super().launch(folder, **options)
        window.set_default_timeout = self.context.set_default_timeout
        window.set_default_timeout(30000)  # Playwright's own, which an earlier test may have changed
        return window


@pytest.fixture(scope="module")
def chrome(tmp_path_factory):
    shared = Chrome(tmp_path_factory.mktemp("review4-chrome"))
    yield shared
    shared.stop()


@pytest.fixture
def server(tmp_path, monkeypatch, chrome):
    """Nothing here may reach a real site or profile, even by mistake."""
    monkeypatch.setenv("MINI_TERMINAL_HOME", str(tmp_path))
    monkeypatch.setattr(instagram, "SETTLE", 0.4)
    monkeypatch.setattr(sync_api, "sync_playwright", chrome.sync_playwright)
    s = Server()
    s.url = f"http://127.0.0.1:{s.server_port}"
    for name, path in (("discord", "/channels/@me"), ("instagram", "/direct/inbox/")):
        monkeypatch.setitem(browser.SITES, name, s.url + path)
        browser.profile(name).mkdir(parents=True)
        sure(browser.profile(name).is_relative_to(tmp_path))
    threading.Thread(target=s.serve_forever, args=(0.01,), daemon=True).start()
    yield s
    s.shutdown()
    s.server_close()


@pytest.fixture
def discord(server):
    d = Discord(headless=True, real_keychain=False, timeout=5, confirm_timeout=5)
    yield d
    d.close()


@pytest.fixture
def insta(server):
    opened = []

    def go(mode=""):
        opened.append(Instagram(f"{browser.SITES['instagram']}?mode={mode}", headless=True, timeout=5))
        return opened[-1]
    yield go
    for ig in opened:
        ig.close()


def outcome(call, *args):
    """What a call raised, or None."""
    try:
        call(*args)
    except Exception as e:
        return e


# ---- a message sent to the wrong chat ----
@needs_chrome
def test_instagram_enter_goes_only_to_the_box_that_was_checked(insta, server, monkeypatch):
    """The user clicks another chat in Chrome just as a message is sent. That chat holds a draft they wrote."""
    ig = insta()
    sam = ig.chats()[0]
    ig.open_chat(sam)

    def switch():
        ig._page.locator('a[href="/direct/t/103/"]').click()
        ig._page.wait_for_function("shown === '103'")
        ig._page.evaluate("document.querySelector('[role=textbox]').textContent = 'never meant to be sent'")
    real, state = ig._read, {"done": False}

    def read():  # the last look at the page before Enter is the one that finds the text in the box
        page = real()
        if page["composers"] == ["for Sam"] and not state["done"]:
            state["done"] = True
            switch()
        return page
    monkeypatch.setattr(ig, "_read", read)
    error = outcome(ig.send, sam, "for Sam")
    sure(state["done"] and error)
    ig._page.wait_for_timeout(200)
    assert server.attempts == []


@needs_chrome
def test_discord_enter_goes_only_to_the_box_that_was_checked(discord, server, monkeypatch):
    discord.chats()
    discord.open_chat(SAM)

    def switch():
        discord._page.evaluate("""() => {
            CHATS.push(['104', 'Sam Lee (direct message)', 'Sam Lee']);
            history.pushState({}, '', '/channels/@me/104'); route();
            document.querySelector('[role=textbox]').textContent = 'never meant to be sent'; }""")
    # The page is looked at twice after typing: once to compare the text, then to find the box again.
    real, state = discord._composer, {"calls": 0}

    def composer(chat):
        box = real(chat)
        state["calls"] += 1
        if state["calls"] == 2:
            switch()
        return box
    monkeypatch.setattr(discord, "_composer", composer)
    error = outcome(discord.send, SAM, "for Sam")
    sure(state["calls"] == 2 and error)
    discord._page.wait_for_timeout(200)
    assert server.attempts == []


@needs_chrome
def test_instagram_a_namesake_is_not_opened_as_the_chat_seen_before(insta, server):
    """Rows have no links here. Sam Lee was opened as 101. Then the list shows only another Sam Lee, 104."""
    ig = insta("nolinks")
    sam = ig.chats()[0]
    sure(sam.id == "name:Sam Lee" and ig.open_chat(sam)[0].text.startswith("Free") and ig._open[1] == "101")
    ig.chats()
    ig._page.evaluate("""() => { document.querySelector('[role=navigation]').remove();
        threads[0] = ['104', 'Sam Lee', 'other Sam', false]; inbox(); }""")
    error = outcome(ig.open_chat, sam)
    if not error:
        ig.send(sam, "for the first Sam")
    assert error and server.attempts == []


# ---- a message falsely confirmed ----
@needs_chrome
def test_discord_an_earlier_message_arriving_late_does_not_confirm_a_new_one(discord, server):
    server.mode = "slow"  # shown at once as being sent, and delivered after 1.5 s
    discord.chats()
    discord.open_chat(SAM)
    discord.confirm_timeout = 0.3
    sure(isinstance(outcome(discord.send, SAM, "ok"), Unconfirmed))
    discord._page.evaluate("MODE = 'never'")  # the next one stays "being sent"
    discord.confirm_timeout = 4
    error = outcome(discord.send, SAM, "ok")
    sure(discord.messages()[-1].text == "ok [not sent yet]" or isinstance(error, NotSent))
    assert error is not None


@needs_chrome
def test_instagram_an_earlier_message_arriving_late_does_not_confirm_a_new_one(insta, server):
    ig = insta("slow-send")
    sam = ig.chats()[0]
    ig.open_chat(sam)
    ig.timeout = 0.3
    sure(isinstance(outcome(ig.send, sam, "on my way"), Unconfirmed))
    ig._page.evaluate("mode = 'vanish'")  # the next one leaves the box and is never sent
    ig.timeout = 4
    error = outcome(ig.send, sam, "on my way")
    sure(sum(m.text == "on my way" for m in ig.messages()) == 1)
    assert error is not None


@needs_chrome
def test_instagram_older_messages_loading_do_not_confirm_a_new_one(insta, server):
    ig = insta("vanish")
    sam = ig.chats()[0]
    ig.open_chat(sam)
    ig._page.evaluate("""() => document.querySelector('[role=textbox]').addEventListener('keydown', () =>
        setTimeout(() => { const pane = document.querySelector('.pane');
                           pane.prepend(message(pane, ['You sent', 'on my way'])); }, 200))""")
    error = outcome(ig.send, sam, "on my way")
    sure(ig.messages()[0].text == "on my way" and server.attempts == ["101:on my way"])
    assert error is not None


@needs_chrome
def test_discord_a_namesake_in_a_group_does_not_confirm_a_message(discord, server):
    server.mode = "never"
    discord.chats()
    discord.open_chat(TRIP)
    discord._page.evaluate("""() => document.querySelector('[role=textbox]').addEventListener('keydown', () =>
        setTimeout(() => arrive('102', 'Jamie', 'yes'), 300))""")
    error = outcome(discord.send, TRIP, "yes")
    sure([m.text for m in discord.messages()[-2:]] == ["yes [not sent yet]", "yes"])
    assert error is not None


# ---- a delivered message called undelivered, which invites sending it twice ----
@needs_chrome
def test_instagram_a_link_preview_does_not_mark_a_message_as_undelivered(insta, server):
    ig = insta()
    sam = ig.chats()[0]
    ig.open_chat(sam)
    ig._page.evaluate("""() => new MutationObserver((_, watcher) => { watcher.disconnect();
        add([...document.querySelectorAll('.message')].pop(), 'span', {}, 'Why most diets fail'); })
        .observe(document.querySelector('.pane'), {childList: true})""")
    ig.timeout = 1.5
    error = outcome(ig.send, sam, "https://example.com/a")
    sure(server.attempts == ["101:https://example.com/a"])
    assert error is None and "not delivered" not in ig.messages()[-1].text


# ---- what the sites could take for abuse ----
@needs_chrome
@pytest.mark.parametrize("status", [429, 403, 503])
def test_discord_refusal_is_said_and_not_answered_with_another_visit(discord, server, status):
    server.status, discord.timeout = status, 0.5
    said = str(outcome(discord.chats))
    sure(len(server.visits) == 1)
    assert "mt check" not in said and str(status) in said


@needs_chrome
def test_discord_is_not_loaded_again_after_a_refusal(discord, server):
    discord.chats()
    server.status, discord.timeout = 429, 0.5
    server.visits.clear()
    for number in ("998", "999"):  # not in the list, so each needs a page load
        sure(outcome(discord.open_chat, Chat(number, "Old Friend")))
    assert len(server.visits) == 1


@needs_chrome
def test_instagram_refusal_while_leaving_a_chat_is_said(insta, server):
    ig = insta("no-inbox-link")
    ig.open_chat(ig.chats()[0])
    server.status, ig.timeout = 429, 0.5
    server.visits.clear()
    said = str(outcome(ig.leave))
    sure(len(server.visits) == 1)
    assert "mt check" not in said and "429" in said


@needs_chrome
def test_discord_page_is_not_touched_after_a_security_check(discord, server):
    discord.chats()
    discord.open_chat(SAM)
    discord._page.evaluate("""() => { const box = document.querySelector('[role=textbox]');
        box.addEventListener('input', () => { if (document.querySelector('[role=dialog]')) return;
            document.body.append(el('div', {role: 'dialog'}, 'Are you human?'));
            box.addEventListener('keydown', e => navigator.sendBeacon('/touched', e.key)); }); }""")
    error = outcome(discord.send, SAM, "hello")
    sure(isinstance(error, NotSignedIn) and isinstance(error, NotSent) and server.attempts == [])
    time.sleep(0.3)
    assert server.touched == []


@needs_chrome
def test_discord_one_list_is_at_most_one_page_load(discord, server):
    server.mode = "lands-always"
    sure(outcome(discord.chats))
    assert len(server.visits) == 1


# ---- wrong or missing messages shown as right ----
@needs_chrome
def test_instagram_a_message_that_is_not_understood_is_never_dropped(insta):
    ig = insta()
    ig.open_chat(ig.chats()[0])
    before = ig.messages()
    ig._page.evaluate("""() => { const row = add(document.querySelector('.pane'), 'div', {role: 'group', tabindex: -1});
        add(row, 'time', {}, '5:02 PM'); add(row, 'img', {alt: 'Photo'}); add(row, 'span', {}, 'Are you coming?'); }""")
    try:
        after = ig.messages()
    except instagram.PageChanged:
        return
    assert len(after) > len(before)


@needs_chrome
def test_discord_says_when_part_of_a_message_is_not_shown(discord):
    discord.chats()
    discord.open_chat(SAM)
    discord._page.evaluate("""() => { const li = row('101', real(clock++), {author: 'Sam Lee', text: 'vote please'});
        li.querySelector('[id^=message-accessories]').prepend(el('div', {}, 'Dinner at 7 or 8?'));
        document.getElementById('log').append(li); }""")
    text = discord.messages()[-1].text
    sure(text.startswith("vote please"))
    assert text != "vote please"


@needs_chrome
def test_discord_a_long_list_is_listed_whole(discord, server):
    """It used to stop at 60 without saying so."""
    server.friends = 200
    chats = discord.chats()
    assert len({c.id for c in chats}) == len(chats) == 203 and chats[-1].name == "Friend 199"
    assert discord.chats() == chats


# ---- calendars ----
LA, TODAY = "America/Los_Angeles", date(2026, 12, 26)


@pytest.fixture
def la():
    import icalendar
    icalendar.use_zoneinfo()  # forgets time zones that other tests' files described
    with local_zone(LA):
        yield
    icalendar.use_zoneinfo()


def event(*lines, uid="1", title="E"):
    return ["BEGIN:VEVENT", f"UID:{uid}", f"SUMMARY:{title}", *lines, "END:VEVENT"]


def ics(*lines):
    return "\r\n".join(["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:x", *lines, "END:VCALENDAR", ""]).encode()


def zoned(offset, zone="Customized Time Zone"):
    """A noon to 1 PM event in a zone that the file describes itself, as Outlook does."""
    return ics("BEGIN:VTIMEZONE", f"TZID:{zone}", "BEGIN:STANDARD", "DTSTART:16010101T000000",
               f"TZOFFSETFROM:{offset}", f"TZOFFSETTO:{offset}", "END:STANDARD", "END:VTIMEZONE",
               *event(f"DTSTART;TZID={zone}:20261226T120000", f"DTEND;TZID={zone}:20261226T130000"))


def free(monkeypatch, *files):
    monkeypatch.setattr(config, "secret", lambda kind, label: label)
    monkeypatch.setattr(cal, "fetch", lambda link: files[int(link)])
    return cal.free([{"label": str(i)} for i in range(len(files))], datetime(2026, 12, 26, 8))


def test_a_zone_described_by_the_file_is_used(la, monkeypatch):
    assert "Free 10:00 AM - 10:00 PM" in free(monkeypatch, zoned("-0500"))  # busy from 9 to 10


def test_two_calendars_can_each_describe_a_zone_of_the_same_name(la, monkeypatch):
    """Noon at -0500 is 9 AM here. It shows as noon, and 9 to 10 AM as free."""
    page = free(monkeypatch, zoned("-0800"), zoned("-0500"))
    sure("Free 01:00 PM - 10:00 PM" in page)
    assert "Free 09:00 AM - 12:00 PM" not in page


def test_a_time_in_an_unknown_zone_is_never_shown_as_certain(la, monkeypatch):
    page = free(monkeypatch, ics(*event("DTSTART;TZID=Head Office:20261226T120000",
                                        "DTEND;TZID=Head Office:20261226T130000")))
    sure("Between 9 AM" in page)
    assert "! 0:" in page and "Maybe free" in page


def test_repeats_cancelled_by_an_old_rule_are_not_shown_as_certain(la):
    rows, skipped = calendar_rows.read_events(ics(*event(
        "DTSTART:20261201T100000", "DTEND:20261201T110000", "RRULE:FREQ=DAILY", "EXRULE:FREQ=WEEKLY;BYDAY=SA")),
        "c", TODAY)  # today is a Saturday
    sure(any(row[0] == TODAY + timedelta(days=1) for row in rows) or skipped)
    assert skipped or all(row[0] != TODAY for row in rows)


def test_a_calendar_that_cannot_be_read_does_not_quote_its_contents(la, monkeypatch):
    page = free(monkeypatch, ics("NOTES my private words"))
    sure("isn't known" in page)
    assert "private words" not in page


def test_an_event_repeating_every_second_does_not_hold_the_app(la):
    class TooSlow(BaseException):  # not an Exception, which the calendar code would take for a broken event
        pass

    def stop(*_):
        raise TooSlow
    old = signal.signal(signal.SIGALRM, stop)
    signal.alarm(5)
    try:
        calendar_rows.read_events(ics(*event("DTSTART:20260101T100000", "RRULE:FREQ=SECONDLY")), "c", TODAY)
        slow = False
    except TooSlow:
        slow = True
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)
    assert not slow


# ---- the stand-ins behave: the same steps without the trouble work ----
@needs_chrome
def test_plain_sends_on_both_pages(discord, insta, server):
    discord.chats()
    discord.open_chat(SAM)
    discord.send(SAM, "ok")
    discord.close()
    ig = insta()
    sam = ig.chats()[0]
    ig.open_chat(sam)
    ig.send(sam, "ok")
    assert server.attempts == ["101:ok", "101:ok"]
