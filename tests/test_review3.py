"""Second look at the screen (app.py, chat.py, dm.py). Each test is a problem that was found there and fixed.

All accounts, sites and people are fake.
"""
import asyncio
import html
import re
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import pytest
from textual import events
from textual.widgets import Input, Static, TextArea

from mini_terminal import chat, config, mail, weather
from mini_terminal.app import MiniTerminal
from mini_terminal.dm import Chat, Message, NotSent, NotSignedIn, Unconfirmed

HOME, JOBS = {"label": "home", "email": "me@example.com"}, {"label": "jobs", "email": "work@example.com"}
ANN, SAM, BO = Chat("1", "Ann", unread=True), Chat("2", "Sam"), Chat("3", "Bo", unread=True)


def listed(uid, name="Sam Lee", account=HOME):
    return mail.Mail(account, uid, name, f"Subject {uid}", datetime.now(timezone.utc), "1",
                     f"{name.split()[0].lower()}@example.com", 3)


def raw(n="1", sender="Sam Lee <sam@example.com>", extra=""):
    return mail._parse(f"From: {sender}\r\nTo: me@example.com\r\nSubject: Subject {n}\r\n{extra}"
                       f"Message-ID: <{n}@example.com>\r\n\r\nBody {n}".encode())


class NotSeen(Exception):
    """Not an AssertionError, so a slow or broken test is never taken for a known problem."""


class World:
    """Fake Gmail and one fake DM site. `gates` holds a call until its Event is set; `fail` makes it fail."""

    def __init__(self):
        self.gates, self.fail = {}, {}
        self.mails = [listed("1", "Ann Ray"), listed("2"), listed("3", "Bo Fox")]
        self.letters = {}
        self.read, self.emails = [], []  # what Gmail was told
        self.list, self.opened, self.sent = [ANN, SAM, BO], [], []  # what the DM site was told

    def note(self, name):
        if gate := self.gates.get(name):
            assert gate.wait(8)
        if error := self.fail.get(name):
            raise error

    # Gmail
    def inbox(self, accounts, show):
        self.note("inbox")
        return [m for m in self.mails if m.uid not in self.read], []  # opened, so no longer unread

    def fetch(self, item):
        self.read.append(item.uid)
        self.note("read")
        return self.letters.get(item.uid) or raw(item.uid, f"{item.sender} <{item.address}>")

    def post(self, account, msg):
        self.emails.append((account["email"], str(msg["To"]), msg.get_content().strip()))
        self.note("post")

    # the DM site
    def chats(self):
        self.note("chats")
        return self.list

    def open_chat(self, item):
        self.opened.append(item.name)
        self.note("open_chat")
        return [Message(item.name, "hello")]

    def messages(self):
        return [Message(self.opened[-1], "hello")]

    def send(self, item, text):
        self.sent.append((item.name, text))
        self.note("send")

    def leave(self):
        pass

    close = leave


class Driver:
    def __init__(self, app, pilot, world):
        self.app, self.pilot, self.world = app, pilot, world

    box = property(lambda self: self.app.query_one("#command", Input))
    title = property(lambda self: str(self.app.query_one("#title", Static).render()))
    status = property(lambda self: str(self.app.query_one("#status", Static).render()))
    text = property(lambda self: str(self.app.query_one("#text", Static).render()))
    rows = property(lambda self: [str(o.prompt) for o in self.app.query_one("#list").options])

    @property
    def drawn(self):
        """Every word really visible in the window, pop-ups and boxes included."""
        svg = re.sub(r"<style.*?</style>|<[^>]+>", " ", self.app.export_screenshot(), flags=re.S)
        return " ".join(html.unescape(svg).split())

    async def until(self, condition):
        end = time.monotonic() + 5
        while not condition():
            if time.monotonic() > end:
                raise NotSeen(f"status={self.status!r} text={self.text[:200]!r}")
            await self.pilot.pause(0.01)

    async def type(self, line):
        self.box.value = line
        await self.pilot.press("enter")
        await self.pilot.pause()

    async def write(self, text, subject="s"):
        """Fill in the box on screen and press Ctrl+S."""
        if boxes := self.app.screen.query(Input):
            boxes.first().value = subject
        self.app.screen.query_one(TextArea).text = text
        await self.pilot.press("ctrl+s")
        await self.pilot.pause()

    async def burst(self, *keys):
        """Keys that reach the app in one go, as when it was busy while the user typed."""
        for key in keys:
            self.app.post_message(events.Key(key, key if len(key) == 1 else None))
        await self.pilot.pause(0.2)

    async def list(self, app="gmail"):
        await self.type(f"open {app}")
        await self.until(self.app.list_showing)

    async def chat(self, number="2"):
        await self.list("discord")
        await self.type(number)
        await self.until(lambda: self.app.chat_ready)

    async def email(self, number="2"):
        await self.list()
        await self.type(number)
        await self.until(lambda: self.app.reading)

    def hold(self, name):
        self.world.gates[name] = threading.Event()

    def release(self, name):
        self.world.gates.pop(name).set()


@pytest.fixture
def run(monkeypatch):
    world = World()
    config.save({"accounts": [HOME]})
    for name, fake in (("inbox", world.inbox), ("read", world.fetch), ("send", world.post)):
        monkeypatch.setattr(mail, name, fake)
    monkeypatch.setattr(chat, "load", lambda site: world)

    @asynccontextmanager
    async def session(size):
        app = MiniTerminal()
        async with app.run_test(size=size, notifications=True) as pilot:
            try:
                yield Driver(app, pilot, world)
            finally:
                for gate in world.gates.values():
                    gate.set()

    def go(test, size=(100, 30)):
        async def inside():
            async with session(size) as d:
                await test(d)
        asyncio.run(inside())
    go.world = world
    return go


# ---- the wrong thing sent, or sent twice ----
def test_an_impatient_enter_does_not_send_an_unconfirmed_message_again(run):
    async def go(d):
        await d.chat()
        d.world.fail["send"] = Unconfirmed("It didn't show up as sent.")
        await d.type("dinner?")
        await d.until(lambda: "Not confirmed" in d.status)
        await d.pilot.press("enter")
        await d.pilot.pause(0.1)
        assert d.world.sent == [("Sam", "dinner?")]
    run(go)


@pytest.mark.parametrize("quick", [True, False])
def test_an_unconfirmed_message_is_sent_again_only_by_a_later_second_enter(run, quick):
    async def go(d):
        await d.chat()
        d.world.fail["send"] = Unconfirmed("It didn't show up as sent.")
        await d.type("dinner?")
        await d.until(lambda: "Not confirmed" in d.status)
        d.world.fail.clear()
        await d.pilot.press("enter")
        assert "Not sent again" in d.status and d.box.value == "dinner?"
        await d.pilot.pause(0 if quick else 0.6)
        await d.pilot.press("enter")
        await d.pilot.pause(0.1)
        assert len(d.world.sent) == (1 if quick else 2)
    run(go)


@pytest.mark.parametrize("error", [Unconfirmed("It didn't show up as sent."), NotSent("The box was busy.")])
def test_the_next_message_is_not_joined_to_one_that_failed(run, error):
    async def go(d):
        await d.chat()
        d.world.fail["send"] = error
        await d.type("dinner?")
        await d.until(lambda: d.box.value)
        d.world.fail.clear()
        await d.pilot.press(*"ok", "enter")
        await d.pilot.pause(0.1)
        assert ("Sam", "dinner?ok") not in d.world.sent
    run(go)


def test_ctrl_s_waits_for_the_letters_typed_before_it(run):
    async def go(d):
        await d.email()
        await d.type("reply")
        await d.pilot.press(*"yes")
        await d.burst(*" if you pay", "ctrl+s")
        await d.until(lambda: d.world.emails)
        assert d.world.emails[0][2] == "yes if you pay"
    run(go)


def test_a_second_enter_does_not_write_to_someone_else(run):
    run.world.mails = [listed("1", "Sam Aaa"), listed("2", "Samuel Bbb")]

    async def go(d):
        await d.list()
        await d.type("email sam")
        await d.burst("2", "enter", "enter")
        assert "samuel@example.com" in d.app.screen.heading and len(d.app.screen_stack) == 2
    run(go)


def test_every_address_a_reply_goes_to_can_be_seen(run):
    blank = chr(0x2800) * 3000
    run.world.letters["2"] = raw("2", extra=f'Reply-To: thief@evil.example, "{blank}" <sam@example.com>\r\n')

    async def go(d):
        await d.email()
        await d.type("reply")
        await d.pilot.pause(0.1)
        assert "sam@example.com>, from" in d.drawn and "evil.example" in d.drawn
    run(go, (80, 24))


@pytest.mark.parametrize("held", ["open_chat", "send"])
def test_a_message_typed_after_a_refused_one_does_not_join_it(run, held):
    """Two messages typed while the chat is still opening, or while the one before is still being sent."""
    async def go(d):
        await d.list("discord")
        d.hold(held)
        await d.type("2")
        if held == "send":
            await d.until(lambda: d.app.chat_ready)
            await d.type("zero")
        await d.pilot.press(*"one", "enter", *"two", "enter")
        assert "Not sent" in d.status and d.box.value == "two"
        d.release(held)
        await d.until(lambda: d.app.chat_ready and not d.app.sending)
        await d.pilot.pause()
        assert "! Not sent one" in d.drawn
        await d.pilot.press("enter")
        await d.until(lambda: ("Sam", "two") in d.world.sent)
        await d.until(lambda: not d.app.sending)
        assert "one" not in dict(d.world.sent).values() and "! Not sent two" not in d.drawn
    run(go)


def test_a_message_typed_after_the_warning_does_not_join_the_text_warned_about(run):
    """Typed again by hand, so nothing had selected it."""
    async def go(d):
        await d.chat()
        d.world.fail["send"] = Unconfirmed("It didn't show up as sent.")
        await d.type("dinner?")
        await d.until(lambda: "Not confirmed" in d.status)
        d.world.fail.clear()
        await d.pilot.press("backspace", *"dinner", "question_mark", "enter")
        assert "Not sent again" in d.status
        await d.pilot.press(*"ok", "enter")
        await d.until(lambda: len(d.world.sent) == 2)
        assert d.world.sent[1] == ("Sam", "ok")
    run(go)


def test_a_message_that_is_not_confirmed_twice_is_listed_once_and_gone_when_sent(run):
    async def go(d):
        await d.chat()
        d.world.fail["send"] = Unconfirmed("It didn't show up as sent.")
        for sent in (1, 2):
            await d.type("dinner?")
            if sent == 2:
                await d.pilot.pause(0.6)
                await d.pilot.press("enter")
            await d.until(lambda: "Not confirmed:" in d.status and len(d.world.sent) == sent and not d.app.sending)
            await d.pilot.pause()
            assert d.text.count("Not confirmed as sent") == 1
        d.world.fail.clear()
        await d.pilot.press("enter")
        await d.pilot.pause(0.6)
        await d.pilot.press("enter")
        await d.until(lambda: "Sent to Sam" in d.status)
        assert "Not confirmed" not in d.text
    run(go)


def test_failed_text_is_replaced_by_typing_after_the_chat_is_reopened_and_half_typed_text_is_not(run):
    async def go(d):
        await d.chat()
        d.world.fail["send"] = NotSent("The box was busy.")
        await d.type("dinner?")
        await d.until(lambda: d.box.value)
        await d.pilot.press("escape")
        await d.type("open 2")
        await d.until(lambda: d.app.chat_ready)
        assert "! Not sent dinner?" in d.drawn
        await d.pilot.press(*"half", "escape")
        await d.type("open 2")
        await d.until(lambda: d.app.chat_ready)
        await d.pilot.press("x")
        assert d.box.value == "halfx"
    run(go)


# ---- a chat or email opened that nobody asked for ----
def test_a_second_enter_does_not_open_a_different_email(run):
    async def go(d):
        await d.list()
        d.hold("read")
        await d.type("2")
        await d.until(lambda: d.world.read)
        await d.pilot.press("enter")
        d.release("read")
        await d.until(lambda: d.app.reading)
        assert set(d.world.read) == {"2"} and "Body 2" in d.text
    run(go)


@pytest.mark.parametrize("app", ["gmail", "discord"])
def test_a_second_enter_after_back_does_not_open_the_first_item(run, app):
    async def go(d):
        await (d.chat() if app == "discord" else d.email())
        await d.pilot.press(*("/back" if app == "discord" else "back"), "enter", "enter")
        await d.pilot.pause(0.1)
        assert "Ann" not in d.world.opened and "1" not in d.world.read
    run(go)


def test_an_enter_meant_for_the_wait_does_not_open_a_chat(run):
    async def go(d):
        await d.list("discord")
        await d.pilot.press("enter")
        await d.pilot.pause(0.1)
        assert d.world.opened == []
    run(go)


@pytest.mark.parametrize("before", [["at", "space"], []])
@pytest.mark.parametrize("rest", ["3", "quit"])
def test_the_rest_of_a_message_is_never_a_command(run, rest, before):
    async def go(d):
        await d.list("discord")
        d.hold("open_chat")
        d.world.fail["open_chat"] = RuntimeError("The page was slow.")
        await d.type("2")
        await d.pilot.press(*"".join(before[:1]), *before[1:])
        d.release("open_chat")
        await d.until(lambda: "Couldn't open" in d.drawn)
        d.world.fail.clear()
        await d.pilot.press(*rest, "enter")
        await d.pilot.pause(0.1)
        assert "Bo" not in d.world.opened and not d.app._exit
        text = ("at " if before else "") + rest
        assert not d.world.sent and "Not sent: this chat isn't open" in d.status and d.box.value == text
        command = text == "quit"  # nothing else was typed, so it isn't listed as a message
        assert (f"! Not sent {text}" in d.drawn) != command and ("type /quit" in d.status) == command
        await d.pilot.press(*"/refresh", "enter")
        await d.until(lambda: d.app.chat_ready)
        await d.pilot.pause()
        assert d.world.opened == ["Sam", "Sam"] and not d.world.sent and (f"! Not sent {text}" in d.drawn) != command
    run(go)


@pytest.mark.parametrize("held", ["open_chat", "send"])
def test_a_site_that_wants_a_login_does_not_turn_a_message_into_a_command(run, held):
    async def go(d):
        await d.list("discord")
        d.world.fail[held] = NotSignedIn("Discord wants you to sign in.")
        d.hold(held)
        await d.type("2")
        if held == "send":
            await d.until(lambda: d.app.chat_ready)
            await d.type("hello")
        await d.pilot.press(*"no", "space")
        d.release(held)
        await d.until(lambda: "mt login discord" in " ".join(d.text.split()))
        await d.pilot.press(*"quit", "enter")
        await d.pilot.pause(0.1)
        assert not d.app._exit and d.app.chat and "Type /quit" in d.text and d.box.value == "no quit"
        if held == "send":  # the first Esc only dismisses the news that the message failed
            await d.pilot.pause(0.6)
            await d.pilot.press("escape")
            await d.pilot.pause()
            assert d.app.chat and not d.app._notifications
        await d.pilot.press("escape")
        await d.pilot.pause()
        assert d.title == "discord" and f"Type quit, then run: {config.command('login discord')}" in " ".join(d.text.split())
        d.world.fail.clear()
        await d.list("discord")
        await d.type("2")
        await d.until(lambda: d.app.chat_ready)
        assert d.box.value == "no quit"
    run(go)


def test_asking_for_a_person_does_not_open_a_group(run):
    run.world.list = [Chat("9", "Ann, Sam, Bo")]

    async def go(d):
        await d.list("discord")
        await d.type("open dm with sam")
        await d.pilot.pause(0.1)
        assert d.world.opened == []
    run(go)


def test_a_chat_that_fails_to_reopen_keeps_the_doubt_about_its_text_and_the_list(run):
    async def go(d):
        await d.chat()
        d.world.fail["send"] = Unconfirmed("It didn't show up as sent.")
        await d.type("dinner?")
        await d.until(lambda: "Not confirmed" in d.status)
        for error in (RuntimeError("The page was slow."), NotSignedIn("Security check.")):
            d.world.fail["open_chat"] = error
            await d.pilot.press("escape")
            await d.type("open 2")
            await d.until(lambda: d.app.problem)
            assert "may already have been sent" in d.status and "! Not confirmed as sent dinner?" in d.drawn
            d.world.fail.pop("open_chat")
            await d.type("/refresh")
            await d.until(lambda: d.app.chat_ready)
            d.box.value = "dinner?"  # typing /refresh had replaced it
        await d.type("/back")
        assert len(d.rows) == 3 and d.app.list_showing()
    run(go)


# ---- a result or a draft lost ----
def test_a_failed_email_is_still_reported_after_a_page_loads(run):
    async def go(d):
        await d.list()
        d.hold("read")
        await d.type("1")
        d.world.fail["post"] = OSError("offline")
        await d.type("email bo")
        await d.write("hello")
        await d.until(lambda: "NOT sent" in d.drawn)
        d.release("read")
        await d.until(lambda: d.app.reading)
        await d.pilot.pause()
        assert "NOT sent" in d.drawn
    run(go)


def test_a_failed_email_is_still_reported_to_someone_who_looked_away(run):
    async def go(d):
        notify = d.app.notify
        d.app.notify = lambda *a, timeout, **k: notify(*a, timeout=timeout / 50, **k)  # 15 s becomes 0.3 s
        await d.list()
        d.hold("post")
        d.world.fail["post"] = OSError("offline")
        await d.type("email bo")
        await d.write("hello")
        await d.type("open gmail")
        d.release("post")
        await d.until(lambda: "NOT sent" in d.drawn)
        await d.pilot.pause(0.6)
        assert "NOT sent" in d.drawn
    run(go)


def test_a_kept_reply_can_be_picked_up_after_a_refresh(run):
    async def go(d):
        await d.email()
        d.world.fail["post"] = OSError("offline")
        await d.type("reply")
        await d.write("a long answer")
        await d.until(lambda: "Your draft is kept" in d.status)
        await d.type("refresh")
        await d.until(d.app.list_showing)
        assert any("Subject 2" in row for row in d.rows)
    run(go)


@pytest.mark.parametrize("error, stays", [(None, False), (OSError("offline"), True), (mail.MaybeSent("Maybe"), True),
                                          (mail.PartlySent("to b@example.com, refused"), True)])
def test_bad_news_about_an_email_stays_until_escape_is_pressed(run, error, stays):
    async def go(d):
        await d.email()
        if error:
            d.world.fail["post"] = error
        await d.type("reply")
        await d.write("hello")
        await d.until(lambda: d.world.emails and not d.app.replying)
        await d.pilot.pause()
        assert ("Press Esc to dismiss" in d.drawn) == stays
        if stays:
            await d.pilot.press("escape")  # too soon to have read it: this one goes back, as usual
            assert d.app.list_showing() and "Press Esc to dismiss" in d.drawn
            await d.type("email bo")
            await d.pilot.press("tab", *"draft")
            await d.pilot.pause(0.6)
            await d.pilot.press("escape")
            await d.pilot.pause()
            assert "Press Esc to dismiss" not in d.drawn and len(d.app.screen_stack) == 2  # the email being written stays
            await d.pilot.press("escape")
            await d.pilot.pause()
            assert len(d.app.screen_stack) == 1
        await d.pilot.press("escape")
        assert d.app.opened == (None if stays else "gmail")
    run(go)


def test_an_email_leaves_the_list_once_its_draft_is_sent_or_emptied(run):
    async def go(d):
        async def refreshed():
            await d.type("open gmail")
            await d.until(lambda: d.app.list_showing())
            await d.pilot.pause(0.05)
            return [row for row in d.rows if "Subject 2" in row]
        await d.email()
        await d.type("reply")
        await d.pilot.press(*"hi", "escape")
        assert ["Draft: Subject 2" in row for row in await refreshed()] == [True]
        for text, error in (("", None), ("hi", None)):
            await d.type(str(1 + next(i for i, row in enumerate(d.rows) if "Subject 2" in row)))
            await d.until(lambda: d.app.reading)
            await d.type("reply")
            d.app.screen.query_one(TextArea).text = text
            await d.pilot.press("ctrl+s" if text else "escape")
            await d.until(lambda: not d.app.replying and len(d.app.screen_stack) == 1)
            assert not d.app.drafted
            assert await refreshed() == []
            d.world.read.clear()
            await refreshed()
    run(go)


def test_a_message_that_was_not_sent_can_be_found_later(run):
    async def go(d):
        await d.chat()
        d.hold("send")
        d.world.fail["send"] = NotSent("The box was busy.")
        await d.type("directions to the house")
        d.box.value = "next"
        d.release("send")
        await d.until(lambda: "Not sent to Sam" in d.status)
        d.app.clear_notifications()  # as after 15 seconds
        await d.type("/refresh")
        await d.until(lambda: d.app.chat_ready)
        await d.pilot.pause()
        assert "directions to the house" in d.drawn
    run(go)


# ---- freezes, crashes and dead ends ----
def test_quitting_does_not_wait_for_a_page_to_load(run):
    async def go():
        app = MiniTerminal()
        async with app.run_test() as pilot:
            d = Driver(app, pilot, run.world)
            d.hold("inbox")
            await d.type("open gmail")
            threading.Timer(2, run.world.gates["inbox"].set).start()
            await d.type("quit")
    start = time.monotonic()
    asyncio.run(go())
    assert time.monotonic() - start < 1.5


@pytest.mark.parametrize("line", ["9" * 4301, "open " + "9" * 4301])
def test_a_huge_number_does_not_close_the_app(run, line):
    async def go(d):
        await d.list()
        await d.type(line)
        assert d.app.is_running
    run(go)


def test_a_failed_city_does_not_stop_a_page_loading(run, monkeypatch):
    def nowhere(name):
        raise RuntimeError("I can't find that city.")
    monkeypatch.setattr(weather, "find_city", nowhere)

    async def go(d):
        d.hold("inbox")
        await d.type("open gmail")
        await d.type("city Nowhere")
        d.release("inbox")
        await d.until(lambda: "can't find" in d.status or d.app.list_showing())
        await d.pilot.pause(0.3)
        assert d.text != "Loading..." or d.app.list_showing()
    run(go)


# ---- easily misread or done by mistake ----
def test_a_sentence_starting_with_quit_does_not_quit(run):
    async def go(d):
        await d.list()
        await d.type("quit your job yet?")
        assert not d.app._exit
    run(go)


def test_a_double_ctrl_s_does_not_skip_the_subject_question(run):
    async def go(d):
        await d.list()
        await d.type("email bo")
        d.app.screen.query_one(TextArea).text = "hello"
        await d.pilot.press("ctrl+s", "ctrl+s")
        await d.pilot.pause(0.1)
        assert not d.world.emails
    run(go)


def test_a_paste_into_the_subject_is_not_cut_silently(run):
    async def go(d):
        await d.list()
        await d.type("email bo")
        d.app.post_message(events.Paste("Party on Friday\nbring the cake"))
        await d.pilot.pause(0.1)
        assert "cake" in d.drawn or "Not pasted" in d.drawn
    run(go)


def test_letters_typed_right_after_reply_are_not_left_behind(run):
    async def go(d):
        await d.email()
        await d.burst(*"reply", "enter", *"yes")
        assert d.box.value == ""
    run(go)


def test_email_says_the_list_is_still_loading(run):
    async def go(d):
        d.hold("inbox")
        await d.type("open gmail")
        await d.type("email sam")
        assert "matches" not in d.status
    run(go)


# ---- the rules above, further ----
def test_an_enter_soon_after_the_people_are_listed_chooses_nobody(run):
    run.world.mails = [listed("1", "Sam Aaa"), listed("2", "Samuel Bbb")]

    async def go(d):
        await d.list()
        await d.type("email sam")
        await d.pilot.press("enter")
        await d.pilot.pause(0.6)
        assert len(d.app.screen_stack) == 1 and len(d.app.contacts) == 2
        await d.pilot.press("enter")  # read by now
        await d.pilot.pause()
        assert "sam@example.com" in d.app.screen.heading
    run(go)


def test_an_arrow_key_shows_the_list_was_read(run):
    async def go(d):
        await d.list("discord")
        await d.pilot.press("down", "enter")
        await d.until(lambda: d.app.chat_ready)
        assert d.world.opened == ["Sam"]
    run(go)


def test_an_email_that_failed_to_open_is_tried_again_by_enter_and_one_opening_is_not_asked_for_twice(run):
    async def go(d):
        await d.list()
        d.hold("read")
        d.world.fail["read"] = OSError("offline")
        await d.type("2")
        await d.pilot.press("enter", "enter")
        d.release("read")
        await d.until(lambda: "Couldn't open that email" in d.status)
        assert d.world.read == ["2"]
        d.world.fail.clear()
        await d.pilot.press("enter")
        await d.until(lambda: d.app.reading)
        assert d.world.read == ["2", "2"]
    run(go)


@pytest.mark.parametrize("line", ["quit", "email bo"])
def test_everything_typed_right_after_opening_an_email_box_lands_in_it(run, line):
    async def go(d):
        await d.email()
        await d.burst(*"reply", "enter", "enter", *line, "ctrl+s")
        assert not d.world.emails  # nobody could have seen yet who it goes to
        await d.pilot.press("ctrl+s")
        await d.until(lambda: d.world.emails)
        assert d.world.emails[0][2] == line and d.box.value == "" and not d.app._exit
    run(go)


def test_escape_keeps_the_letters_typed_before_it_in_the_draft(run):
    async def go(d):
        await d.email()
        await d.type("reply")
        await d.burst(*"yes", "escape")
        assert list(d.app.drafts.values()) == ["yes"]
    run(go)


def test_a_reply_to_many_says_how_many_and_cuts_only_names(run):
    many = ", ".join(f"Person{'n' * 40} <p{i}@example.com>" for i in range(30))
    run.world.letters["2"] = raw("2", extra=f"Reply-To: {many}\r\n")

    async def go(d):
        await d.email()
        await d.type("reply")
        await d.pilot.pause(0.1)
        assert "30 addresses" in d.drawn and all(f"<p{i}@example.com>" in d.app.screen.heading for i in range(30))
        assert "n" * 30 not in d.app.screen.heading and "Ctrl+S sends" in d.drawn
    run(go, (80, 24))


@pytest.mark.parametrize("line", ["exit now", "help me", "back to work", "refresh please", "reply to sam"])
def test_a_sentence_starting_with_a_command_does_nothing(run, line):
    async def go(d):
        await d.email()
        await d.type(line)
        assert d.app.reading and "I don't know" in d.status and len(d.app.screen_stack) == 1
    run(go)


@pytest.mark.parametrize("first", ["A", "B"])
def test_only_the_last_city_asked_for_is_used(run, monkeypatch, first):
    found = {name: threading.Event() for name in "AB"}
    monkeypatch.setattr(weather, "find_city", lambda name: (found[name].wait(8), {"name": name})[1])
    monkeypatch.setattr(weather, "forecast", lambda city: f"weather in {city['name']}")

    async def go(d):
        await d.type("city A")
        await d.type("city B")
        for name in sorted(found, key=lambda name: name != first):
            found[name].set()
            await d.pilot.pause(0.2)
        await d.until(lambda: "weather in" in d.text)
        assert "weather in B" in d.text and d.app.cfg["city"]["name"] == "B"
    run(go)


def test_a_city_found_after_the_user_moved_on_changes_nothing(run, monkeypatch):
    slow = threading.Event()
    monkeypatch.setattr(weather, "find_city", lambda name: (slow.wait(8), {"name": name})[1])

    async def go(d):
        await d.type("city A")
        await d.list()
        slow.set()
        await d.pilot.pause(0.2)
        assert d.app.opened == "gmail" and d.app.list_showing()
    run(go)
